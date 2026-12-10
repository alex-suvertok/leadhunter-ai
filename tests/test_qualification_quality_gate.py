"""Tests for research quality gate + deterministic manual-review rules (Phase 6.3.1)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from django.contrib.auth import get_user_model
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from apps.companies.models import Company, CompanyResearch
from apps.leads.models import Lead, LeadAnalysis, LeadQualificationExecution
from integrations.qualification.eligibility import evaluate_qualification_eligibility
from integrations.qualification.exceptions import QualificationInputError
from integrations.qualification.orchestration import (
    QualificationFailureCategory,
    QualificationPipelineStatus,
    run_qualification_pipeline,
)
from integrations.qualification.persistence import persist_qualification_analysis
from integrations.qualification.schemas import QualificationOutput
from integrations.qualification.service import (
    build_analysis_payload,
    prepare_qualification_request,
    run_gemini_qualification,
    validate_provider_output,
)
from integrations.research.quality import evaluate_research_quality


def _signals(detected_count: int) -> dict:
    specs = [
        ("ecom_product_catalog", "ecommerce"),
        ("delivery_general", "delivery"),
        ("support_phone", "support"),
    ]
    items = []
    for i, (key, cat) in enumerate(specs):
        det = i < detected_count
        items.append({
            "key": key, "category": cat, "detected": det,
            "confidence": "medium" if det else "none",
            "status": "detected" if det else "not_detected",
            "source_url": "https://shop.example.ua/",
            "evidence": [{"kind": "text", "value": f"evidence-{key}", "source_url": "https://shop.example.ua/"}] if det else [],
        })
    return {"source_url": "https://shop.example.ua/", "signals": items,
            "metadata": {"total": 3, "detected": detected_count, "not_detected": 3 - detected_count, "unknown": 0}}


def _record(*, text_len=600, title="Shop", detected=3, status="success"):
    return CompanyResearch(
        status=status,
        page_data={"title": title, "visible_text": "x" * text_len, "h1": ["H"], "internal_links": ["https://shop.example.ua/c"]},
        signals=_signals(detected),
    )


# --- Evaluator boundaries (no DB needed) ---

@pytest.mark.parametrize("text_len,expected", [(199, "insufficient_data"), (200, "needs_review"), (499, "needs_review"), (500, "ready")])
def test_quality_text_boundaries(text_len, expected):
    result = evaluate_research_quality(_record(text_len=text_len, detected=3))
    assert result.readiness == expected


def test_quality_zero_detected_is_insufficient_even_with_text():
    assert evaluate_research_quality(_record(text_len=1000, detected=0)).readiness == "insufficient_data"


def test_quality_missing_title_is_needs_review():
    assert evaluate_research_quality(_record(text_len=600, detected=3, title="")).readiness == "needs_review"


def test_quality_malformed_data_is_safe():
    rec = CompanyResearch(status="success", page_data=None, signals="broken")  # type: ignore[arg-type]
    result = evaluate_research_quality(rec)
    assert result.readiness == "insufficient_data"
    assert result.text_length == 0 and result.signals_detected == 0


# --- Fixtures for entry-point tests ---

@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua", country="UA")


@pytest.fixture
def lead(company: Company) -> Lead:
    return Lead.objects.create(company=company)


def _persisted_research(company, *, text_len=600, title="Shop", detected=3, status=CompanyResearch.Status.SUCCESS):
    return CompanyResearch.objects.create(
        company=company, status=status,
        requested_url="https://shop.example.ua/", final_url="https://shop.example.ua/",
        page_data={"requested_url": "https://shop.example.ua/", "final_url": "https://shop.example.ua/",
                   "status_code": 200, "content_type": "text/html; charset=utf-8", "title": title,
                   "meta_description": "desc", "canonical_url": "https://shop.example.ua/",
                   "h1": ["H"], "h2": [], "visible_text": "x" * text_len,
                   "internal_links": ["https://shop.example.ua/c"], "external_links": []},
        signals=_signals(detected),
    )


def _valid_output(prepared, *, confidence=0.66, manual_required=False, opp_basis="inference", validation_needed=True):
    reg = prepared.qualification_input.evidence_registry
    primary = next(i.id for i in reg if i.id.startswith("signal:"))
    research_lim = next(i.id for i in reg if i.id.startswith("research:limitation:"))
    return {
        "schema_version": "ai-qualification-output.v1",
        "business_summary": "Shop is an online retailer.",
        "business_type": "ecommerce_retailer",
        "lead_qualification": {
            "summary": "Relevant ecommerce lead.",
            "business_type": "ecommerce_retailer",
            "target_market_fit": {"fit": "good", "reason": "Visible storefront signals.", "evidence_ids": [primary]},
            "reasons": [{"text": "Visible catalog evidence.", "evidence_ids": [primary]}],
            "ai_score": 72,
            "confidence": confidence,
            "manual_review": {"required": manual_required, "reason": "Model review note.", "evidence_ids": [research_lim]},
        },
        "automation_opportunities": [{
            "title": "Order intake automation",
            "description": "Visible catalog signals suggest order workflow.",
            "category": "order_processing",
            "basis": opp_basis,
            "evidence_ids": [primary],
            "confidence": 0.6,
            "validation_needed": validation_needed,
            "validation_question": "How are orders processed?" if validation_needed else None,
        }],
        "risks_and_limitations": [{"text": "Homepage-only evidence.", "evidence_ids": [research_lim]}],
        "reasoning_summary": "Based on trusted homepage evidence only.",
    }


class FakeProvider:
    def __init__(self, prepared_factory=None, **output_kwargs):
        self.calls = 0
        self._factory = prepared_factory
        self._kwargs = output_kwargs

    def qualify(self, prepared):
        self.calls += 1
        data = _valid_output(prepared, **self._kwargs)
        return SimpleNamespace(
            output=QualificationOutput.model_validate(data),
            provider="gemini", model="fake-model", prompt_version="qualification-gemini-v1",
        )


# --- Eligibility helper ---

def test_eligibility_status_and_quality():
    assert evaluate_qualification_eligibility(_record(status="failed")).allowed is False
    assert evaluate_qualification_eligibility(_record(status="unsupported")).allowed is False
    insuff = evaluate_qualification_eligibility(_record(text_len=0, detected=0))
    assert insuff.allowed is False and insuff.failure_code == "insufficient_research_data"
    review = evaluate_qualification_eligibility(_record(text_len=300, detected=2))
    assert review.allowed is True and review.force_manual_review is True
    ready = evaluate_qualification_eligibility(_record())
    assert ready.allowed is True and ready.force_manual_review is False


# --- Direct service entry point ---

def test_direct_service_rejects_insufficient_before_provider(company, lead):
    research = _persisted_research(company, text_len=0, detected=0)
    provider = FakeProvider()
    with pytest.raises(QualificationInputError):
        run_gemini_qualification(company=company, company_research=research, lead=lead, provider=provider)
    assert provider.calls == 0


@pytest.mark.parametrize("bad_status", [CompanyResearch.Status.FAILED, CompanyResearch.Status.BLOCKED, CompanyResearch.Status.UNSUPPORTED])
def test_direct_service_rejects_non_success(company, lead, bad_status):
    research = _persisted_research(company, status=bad_status)
    provider = FakeProvider()
    with pytest.raises(QualificationInputError):
        run_gemini_qualification(company=company, company_research=research, lead=lead, provider=provider)
    assert provider.calls == 0


def test_direct_service_needs_review_forces_manual_review(company, lead):
    research = _persisted_research(company, text_len=300, detected=2)
    provider = FakeProvider(manual_required=False)
    payload = run_gemini_qualification(company=company, company_research=research, lead=lead, provider=provider)
    assert provider.calls == 1
    assert payload.manual_review_required is True
    assert "research_quality_needs_review" in payload.manual_review_reasons
    assert payload.evidence["manual_review"]["required"] is True


def test_direct_service_ready_no_forced_review(company, lead):
    research = _persisted_research(company)  # ready: 600 chars, 3 detected, title
    provider = FakeProvider(manual_required=False)
    payload = run_gemini_qualification(company=company, company_research=research, lead=lead, provider=provider)
    assert payload.manual_review_required is False
    assert payload.manual_review_reasons == []


# --- Manual review rules via build_analysis_payload ---

def _payload_for(company, lead, research, **out_kwargs):
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    validated = validate_provider_output(_valid_output(prepared, **out_kwargs), prepared)
    return build_analysis_payload(validated, prepared, provider="gemini", model="m", prompt_version="v"), validated


def test_low_confidence_forces_review(company, lead):
    research = _persisted_research(company)
    payload, validated = _payload_for(company, lead, research, confidence=0.59)
    assert payload.manual_review_required is True
    assert "low_confidence" in payload.manual_review_reasons
    assert validated.manual_review_required is False  # validated output not mutated


def test_confidence_exactly_060_does_not_trigger(company, lead):
    research = _persisted_research(company)
    payload, _ = _payload_for(company, lead, research, confidence=0.60)
    assert "low_confidence" not in payload.manual_review_reasons
    assert payload.manual_review_required is False


def test_model_review_reasons_preserved_and_deduped(company, lead):
    research = _persisted_research(company, text_len=300, detected=2)  # needs_review
    payload, _ = _payload_for(company, lead, research, confidence=0.5, manual_required=True)
    assert payload.manual_review_required is True
    assert "model_manual_review_required" in payload.manual_review_reasons
    assert "research_quality_needs_review" in payload.manual_review_reasons
    assert "low_confidence" in payload.manual_review_reasons
    assert len(payload.manual_review_reasons) == len(set(payload.manual_review_reasons))


def test_inference_without_validation_forces_review(company, lead):
    research = _persisted_research(company)
    payload, validated = _payload_for(
        company, lead, research, opp_basis="inference", validation_needed=False
    )
    assert payload.manual_review_required is True
    assert "opportunity[0]:inference_without_validation" in payload.manual_review_reasons
    assert validated.manual_review_required is False


def test_inference_with_validation_preserves_behavior(company, lead):
    research = _persisted_research(company)
    payload, _ = _payload_for(company, lead, research, opp_basis="inference", validation_needed=True)
    assert "opportunity[0]:inference_without_validation" not in payload.manual_review_reasons
    assert payload.manual_review_required is False


def test_persisted_review_state_consistent(company, lead):
    research = _persisted_research(company, text_len=300, detected=2)
    provider = FakeProvider(manual_required=False)
    payload = run_gemini_qualification(company=company, company_research=research, lead=lead, provider=provider)
    analysis = persist_qualification_analysis(lead=lead, company_research=research, payload=payload)
    assert analysis.evidence["manual_review"]["required"] is True
    assert set(analysis.evidence["manual_review"]["reasons"]) == set(payload.manual_review_reasons)


# --- Orchestration entry point ---

def test_orchestration_rejects_insufficient_without_provider(company, lead, monkeypatch):
    research = _persisted_research(company, text_len=10, detected=0)
    called = {"n": 0}
    monkeypatch.setattr(
        "integrations.qualification.orchestration.run_gemini_qualification",
        lambda **kw: called.__setitem__("n", called["n"] + 1),
    )
    result = run_qualification_pipeline(lead=lead, company_research=research)
    assert called["n"] == 0
    assert result.status == QualificationPipelineStatus.INELIGIBLE
    assert result.failure_category == QualificationFailureCategory.INSUFFICIENT_RESEARCH_DATA
    assert result.analysis_id is None
    assert LeadAnalysis.objects.count() == 0


# --- API entry point ---

@pytest.fixture
def auth_client(db):
    user = get_user_model().objects.create_user(username="svc_gate", password="test-pass-123")
    token = Token.objects.create(user=user)
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
    return client


def test_api_rejects_insufficient_research(auth_client, company, lead, monkeypatch):
    research = _persisted_research(company, text_len=0, detected=0)
    called = {"n": 0}
    monkeypatch.setattr(
        "apps.leads.views.run_qualification_pipeline",
        lambda **kw: called.__setitem__("n", called["n"] + 1),
    )
    resp = auth_client.post(
        f"/api/v1/leads/{lead.id}/qualify/",
        {"company_research_id": research.id},
        format="json",
        HTTP_IDEMPOTENCY_KEY="gate-insufficient-1",
    )
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "insufficient_research_data"
    assert called["n"] == 0
    assert LeadQualificationExecution.objects.count() == 0
    assert LeadAnalysis.objects.count() == 0
