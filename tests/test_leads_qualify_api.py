"""API tests for POST /api/v1/leads/{lead_id}/qualify/ (Phase 5.6.1)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model
from django.db import IntegrityError
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from apps.companies.models import Company, CompanyResearch
from apps.leads.models import Lead, LeadAnalysis, LeadQualificationExecution
from integrations.qualification.orchestration import (
    QualificationFailureCategory,
    QualificationPipelineStatus,
)


@dataclass
class FakeResult:
    status: str
    lead_id: int | None = None
    company_id: int | None = None
    company_research_id: int | None = None
    analysis_id: int | None = None
    ai_score: int | None = None
    deterministic_score: int | None = None
    final_score: int | None = None
    manual_review_required: bool | None = None
    manual_review_reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    provider: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    duration_ms: int | None = None
    failure_category: str | None = None
    error_message: str | None = None


def _signals_payload() -> dict:
    sig = [
        {"key": "ecom_product_catalog", "category": "ecommerce", "detected": True, "confidence": "medium", "status": "detected", "source_url": "https://ager.ua/uk/", "evidence": [{"kind": "text", "value": "Інтернет-магазин", "source_url": "https://ager.ua/uk/"}]},
        {"key": "delivery_general", "category": "delivery", "detected": True, "confidence": "low", "status": "detected", "source_url": "https://ager.ua/uk/", "evidence": [{"kind": "text", "value": "Доставка по всій Україні", "source_url": "https://ager.ua/uk/"}]},
        {"key": "support_phone", "category": "support", "detected": True, "confidence": "high", "status": "detected", "source_url": "https://ager.ua/uk/", "evidence": [{"kind": "text", "value": "+3800000000", "source_url": "https://ager.ua/uk/"}]},
    ]
    return {"source_url": "https://ager.ua/uk/", "signals": sig, "metadata": {"total": 3, "detected": 3, "not_detected": 0, "unknown": 0}}


def _page_data() -> dict:
    return {"requested_url": "https://ager.ua/uk/", "final_url": "https://ager.ua/uk/", "status_code": 200, "content_type": "text/html", "title": "AGER", "meta_description": "desc", "canonical_url": "https://ager.ua/uk/", "h1": ["H1"], "h2": ["H2"], "visible_text": "AGER clothing store. Delivery across Ukraine. " * 12, "internal_links": ["https://ager.ua/uk/cat/"], "external_links": []}


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(name="AGER", domain="ager.ua", website="https://ager.ua", country="UA")


@pytest.fixture
def lead(company: Company) -> Lead:
    return Lead.objects.create(company=company, status=Lead.Status.NEW)


@pytest.fixture
def research(company: Company) -> CompanyResearch:
    return CompanyResearch.objects.create(company=company, status=CompanyResearch.Status.SUCCESS, requested_url="https://ager.ua/uk/", final_url="https://ager.ua/uk/", page_data=_page_data(), signals=_signals_payload())


@pytest.fixture
def api_client() -> APIClient:
    return APIClient()


@pytest.fixture
def auth_client(db) -> APIClient:
    user = get_user_model().objects.create_user(username="svc_qualify", password="test-pass-123")
    token = Token.objects.create(user=user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
    return client


def _url(lead_id: int) -> str:
    return f"/api/v1/leads/{lead_id}/qualify/"


def _completed_result(lead: Lead, research: CompanyResearch, analysis_id: int) -> FakeResult:
    return FakeResult(status=QualificationPipelineStatus.COMPLETED, lead_id=lead.id, company_id=lead.company_id, company_research_id=research.id, analysis_id=analysis_id, ai_score=75, deterministic_score=6, final_score=75, manual_review_required=False, manual_review_reasons=(), warnings=("homepage_only",), provider="gemini", model="gemini-3.5-flash-lite", prompt_version="qualification-gemini-v1", duration_ms=1234)


def _mk_analysis(lead: Lead, research: CompanyResearch) -> LeadAnalysis:
    return LeadAnalysis.objects.create(lead=lead, company_research=research, ai_score=75, deterministic_score=6, final_score=75, confidence=Decimal("0.850"), reason="Reason", opportunities=[{"title": "Opp"}], evidence={"final_score_policy": "ai_score_mvp"}, ai_provider="gemini", ai_model="gemini-3.5-flash-lite", prompt_version="qualification-gemini-v1")


def test_unauthenticated_request_rejected(api_client: APIClient, lead: Lead, research: CompanyResearch) -> None:
    resp = api_client.post(_url(lead.id), {"company_research_id": research.id}, format="json")
    assert resp.status_code == status.HTTP_401_UNAUTHORIZED


def test_existing_read_endpoints_remain_unauthenticated(api_client: APIClient, lead: Lead) -> None:
    assert api_client.get("/api/v1/leads/").status_code == status.HTTP_200_OK
    assert api_client.get(f"/api/v1/leads/{lead.id}/").status_code == status.HTTP_200_OK


@pytest.mark.parametrize("body", [{}, {"company_research_id": "abc"}, {"company_research_id": 0}, {"company_research_id": -1}])
def test_invalid_request_body_rejected_before_pipeline(auth_client: APIClient, lead: Lead, monkeypatch: pytest.MonkeyPatch, body: dict) -> None:
    called = {"n": 0}
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: called.__setitem__("n", called["n"] + 1))
    resp = auth_client.post(_url(lead.id), body, format="json", HTTP_IDEMPOTENCY_KEY="k-1")
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert called["n"] == 0
    assert LeadQualificationExecution.objects.count() == 0


def test_unexpected_request_field_rejected(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"n": 0}
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: called.__setitem__("n", called["n"] + 1))
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id, "extra": "nope"}, format="json", HTTP_IDEMPOTENCY_KEY="k-2")
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert called["n"] == 0
    assert LeadQualificationExecution.objects.count() == 0


def test_missing_idempotency_key_rejected(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"n": 0}
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: called.__setitem__("n", called["n"] + 1))
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json")
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert resp.json()["error"]["code"] == "missing_idempotency_key"
    assert called["n"] == 0
    assert LeadQualificationExecution.objects.count() == 0


def test_malformed_idempotency_key_rejected(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"n": 0}
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: called.__setitem__("n", called["n"] + 1))
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="bad key with spaces")
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert resp.json()["error"]["code"] == "invalid_idempotency_key"
    assert called["n"] == 0


def test_nonexistent_lead_returns_404(auth_client: APIClient, research: CompanyResearch) -> None:
    resp = auth_client.post(_url(999999), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-404")
    assert resp.status_code == status.HTTP_404_NOT_FOUND


def test_nonexistent_research_returns_404(auth_client: APIClient, lead: Lead, monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"n": 0}
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: called.__setitem__("n", called["n"] + 1))
    resp = auth_client.post(_url(lead.id), {"company_research_id": 999999}, format="json", HTTP_IDEMPOTENCY_KEY="k-404b")
    assert resp.status_code == status.HTTP_404_NOT_FOUND
    assert called["n"] == 0
    assert LeadQualificationExecution.objects.count() == 0


def test_company_identity_mismatch_rejected_before_pipeline(auth_client: APIClient, lead: Lead, monkeypatch: pytest.MonkeyPatch) -> None:
    other = Company.objects.create(name="Other", domain="other.example", website="https://other.example")
    other_research = CompanyResearch.objects.create(company=other, status=CompanyResearch.Status.SUCCESS)
    called = {"n": 0}
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: called.__setitem__("n", called["n"] + 1))
    resp = auth_client.post(_url(lead.id), {"company_research_id": other_research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-mm")
    assert resp.status_code == status.HTTP_409_CONFLICT
    assert resp.json()["error"]["code"] == "identity_mismatch"
    assert called["n"] == 0
    assert LeadQualificationExecution.objects.count() == 0


@pytest.mark.parametrize("bad_status", [CompanyResearch.Status.FAILED, CompanyResearch.Status.BLOCKED, CompanyResearch.Status.UNSUPPORTED])
def test_non_success_research_rejected_before_pipeline(auth_client: APIClient, lead: Lead, company: Company, bad_status: str, monkeypatch: pytest.MonkeyPatch) -> None:
    bad = CompanyResearch.objects.create(company=company, status=bad_status)
    called = {"n": 0}
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: called.__setitem__("n", called["n"] + 1))
    resp = auth_client.post(_url(lead.id), {"company_research_id": bad.id}, format="json", HTTP_IDEMPOTENCY_KEY=f"k-{bad_status}")
    assert resp.status_code == status.HTTP_409_CONFLICT
    assert resp.json()["error"]["code"] == "ineligible_research_status"
    assert called["n"] == 0
    assert LeadQualificationExecution.objects.count() == 0


def test_successful_execution_creates_claim_and_returns_safe_response(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    analysis = _mk_analysis(lead, research)
    called = {"n": 0}

    def fake(*, lead, company_research, provider=None):
        called["n"] += 1
        assert company_research.id == research.id
        assert provider is None
        return _completed_result(lead, company_research, analysis.id)

    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", fake)
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-success")

    assert resp.status_code == status.HTTP_200_OK
    body = resp.json()
    assert body["status"] == "completed"
    assert body["lead_id"] == lead.id
    assert body["company_research_id"] == research.id
    assert body["analysis_id"] == analysis.id
    assert body["scores"] == {"ai": 75, "deterministic": 6, "final": 75}
    assert body["confidence"] == "0.850"
    assert body["manual_review_required"] is False
    assert body["provider"] == "gemini"
    assert body["model"] == "gemini-3.5-flash-lite"
    assert body["prompt_version"] == "qualification-gemini-v1"
    assert "evidence" not in body
    assert "response_payload" not in body
    assert "api_key" not in str(body).lower()
    assert "raw_response" not in str(body).lower()
    assert called["n"] == 1

    ex = LeadQualificationExecution.objects.get(idempotency_key="k-success")
    assert ex.status == LeadQualificationExecution.Status.COMPLETED
    assert ex.analysis_id == analysis.id
    assert ex.http_status == 200
    assert ex.response_payload["status"] == "completed"


def test_same_key_same_request_returns_stored_result_without_second_call(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    analysis = _mk_analysis(lead, research)
    called = {"n": 0}

    def fake(**kwargs):
        called["n"] += 1
        return _completed_result(lead, research, analysis.id)

    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", fake)
    first = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-replay")
    second = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-replay")

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["idempotent_replay"] is True
    assert second.json()["analysis_id"] == analysis.id
    assert called["n"] == 1
    assert LeadQualificationExecution.objects.filter(idempotency_key="k-replay").count() == 1


def test_same_key_different_payload_returns_409(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    other_research = CompanyResearch.objects.create(company=lead.company, status=CompanyResearch.Status.SUCCESS, page_data=_page_data(), signals=_signals_payload())
    called = {"n": 0}
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: called.__setitem__("n", called["n"] + 1) or _completed_result(lead, research, _mk_analysis(lead, research).id))

    first = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-conflict")
    assert first.status_code == 200

    second = auth_client.post(_url(lead.id), {"company_research_id": other_research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-conflict")
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "idempotency_key_conflict"
    assert called["n"] == 1


def test_processing_duplicate_returns_409_without_call(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.leads.views import LeadViewSet
    fp = LeadViewSet()._request_fingerprint(lead_id=lead.id, company_research_id=research.id)
    LeadQualificationExecution.objects.create(lead=lead, company_research=research, idempotency_key="k-processing", request_fingerprint=fp, status=LeadQualificationExecution.Status.PROCESSING)
    called = {"n": 0}
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: called.__setitem__("n", called["n"] + 1))
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-processing")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "duplicate_processing_execution"
    assert called["n"] == 0


def test_failed_execution_replay_does_not_trigger_new_call(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"n": 0}

    def fail(**kwargs):
        called["n"] += 1
        return FakeResult(status=QualificationPipelineStatus.FAILED, lead_id=lead.id, company_id=lead.company_id, company_research_id=research.id, failure_category=QualificationFailureCategory.PROVIDER_TIMEOUT, error_message="Gemini request timed out.", duration_ms=120000)

    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", fail)
    first = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-failed")
    assert first.status_code == 504
    assert called["n"] == 1

    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: (_ for _ in ()).throw(AssertionError("must not be called")))
    second = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-failed")
    assert second.status_code == 504
    assert second.json()["idempotent_replay"] is True
    assert second.json()["error"]["code"] == QualificationFailureCategory.PROVIDER_TIMEOUT
    assert LeadQualificationExecution.objects.filter(idempotency_key="k-failed").count() == 1


def test_new_key_after_completed_execution_allows_new_execution(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    a1 = _mk_analysis(lead, research)
    a2 = _mk_analysis(lead, research)
    results = iter([_completed_result(lead, research, a1.id), _completed_result(lead, research, a2.id)])
    called = {"n": 0}

    def fake(**kwargs):
        called["n"] += 1
        return next(results)

    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", fake)
    r1 = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-new-1")
    r2 = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-new-2")
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert called["n"] == 2
    assert LeadQualificationExecution.objects.count() == 2


def test_active_processing_target_blocks_different_key(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    from apps.leads.views import LeadViewSet
    fp = LeadViewSet()._request_fingerprint(lead_id=lead.id, company_research_id=research.id)
    LeadQualificationExecution.objects.create(lead=lead, company_research=research, idempotency_key="k-active", request_fingerprint=fp, status=LeadQualificationExecution.Status.PROCESSING)
    called = {"n": 0}
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: called.__setitem__("n", called["n"] + 1))
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-other")
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "duplicate_processing_execution"
    assert called["n"] == 0


@pytest.mark.django_db(transaction=True)
def test_db_unique_key_prevents_duplicate_same_idempotency_key(lead: Lead, research: CompanyResearch) -> None:
    from django.core.exceptions import ValidationError
    LeadQualificationExecution.objects.create(lead=lead, company_research=research, idempotency_key="k-db-uniq", request_fingerprint="a" * 64, status=LeadQualificationExecution.Status.COMPLETED)
    with pytest.raises((IntegrityError, ValidationError)):
        LeadQualificationExecution.objects.create(lead=lead, company_research=research, idempotency_key="k-db-uniq", request_fingerprint="a" * 64, status=LeadQualificationExecution.Status.COMPLETED)


@pytest.mark.django_db(transaction=True)
def test_db_constraint_prevents_two_processing_for_same_target(lead: Lead, research: CompanyResearch) -> None:
    from django.core.exceptions import ValidationError
    LeadQualificationExecution.objects.create(lead=lead, company_research=research, idempotency_key="k-proc-1", request_fingerprint="b" * 64, status=LeadQualificationExecution.Status.PROCESSING)
    with pytest.raises((IntegrityError, ValidationError)):
        LeadQualificationExecution.objects.create(lead=lead, company_research=research, idempotency_key="k-proc-2", request_fingerprint="b" * 64, status=LeadQualificationExecution.Status.PROCESSING)


def test_provider_timeout_maps_to_504_and_stores_failed_execution(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: FakeResult(status=QualificationPipelineStatus.FAILED, lead_id=lead.id, company_id=lead.company_id, company_research_id=research.id, failure_category=QualificationFailureCategory.PROVIDER_TIMEOUT, error_message="timeout", duration_ms=120000))
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-timeout")
    assert resp.status_code == 504
    body = resp.json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == QualificationFailureCategory.PROVIDER_TIMEOUT
    ex = LeadQualificationExecution.objects.get(idempotency_key="k-timeout")
    assert ex.status == LeadQualificationExecution.Status.FAILED
    assert ex.http_status == 504


def test_provider_config_maps_to_503(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: FakeResult(status=QualificationPipelineStatus.FAILED, lead_id=lead.id, company_id=lead.company_id, company_research_id=research.id, failure_category=QualificationFailureCategory.PROVIDER_CONFIG, error_message="missing key"))
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-cfg")
    assert resp.status_code == 503


def test_output_validation_failure_maps_to_502(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: FakeResult(status=QualificationPipelineStatus.FAILED, lead_id=lead.id, company_id=lead.company_id, company_research_id=research.id, failure_category=QualificationFailureCategory.OUTPUT_VALIDATION, error_message="bad output"))
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-val")
    assert resp.status_code == 502
    assert resp.json()["error"]["code"] == "output_validation"


def test_persistence_failure_returns_500_and_no_success_claim(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: FakeResult(status=QualificationPipelineStatus.FAILED, lead_id=lead.id, company_id=lead.company_id, company_research_id=research.id, analysis_id=None, ai_score=75, failure_category=QualificationFailureCategory.PERSISTENCE, error_message="db error"))
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-persist")
    assert resp.status_code == 500
    body = resp.json()
    assert body["status"] == "failed"
    assert body["error"]["code"] == "persistence"
    assert body.get("analysis_id") is None


def test_ineligible_pipeline_result_maps_to_409(auth_client: APIClient, lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("apps.leads.views.run_qualification_pipeline", lambda **kw: FakeResult(status=QualificationPipelineStatus.INELIGIBLE, lead_id=lead.id, company_id=lead.company_id, company_research_id=research.id, failure_category=QualificationFailureCategory.INELIGIBLE_RESEARCH_STATUS, error_message="not eligible"))
    resp = auth_client.post(_url(lead.id), {"company_research_id": research.id}, format="json", HTTP_IDEMPOTENCY_KEY="k-inelig")
    assert resp.status_code == 409
    assert resp.json()["status"] == "ineligible"


def test_get_method_not_allowed(auth_client: APIClient, lead: Lead) -> None:
    resp = auth_client.get(_url(lead.id))
    assert resp.status_code == status.HTTP_405_METHOD_NOT_ALLOWED
