"""Tests for qualification orchestration pipeline (Phase 5.4.3)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from apps.companies.models import Company, CompanyResearch
from apps.leads.models import Lead, LeadAnalysis
from integrations.qualification.exceptions import (
    QualificationPersistenceError,
    QualificationProviderAuthError,
    QualificationProviderConfigError,
    QualificationProviderNetworkError,
    QualificationProviderQuotaError,
    QualificationProviderResponseError,
    QualificationProviderTimeoutError,
    QualificationSemanticError,
)
from integrations.qualification.orchestration import (
    QualificationFailureCategory,
    QualificationPipelineStatus,
    run_qualification_pipeline,
)
from integrations.qualification.service import QualificationAnalysisPayload


def _signals_payload() -> dict:
    return {
        "source_url": "https://ager.ua/uk/",
        "signals": [
            {
                "key": "ecom_product_catalog",
                "category": "ecommerce",
                "detected": True,
                "confidence": "medium",
                "status": "detected",
                "source_url": "https://ager.ua/uk/",
                "evidence": [
                    {"kind": "text", "value": "Інтернет-магазин одягу", "source_url": "https://ager.ua/uk/"},
                ],
            },
            {
                "key": "support_phone",
                "category": "support",
                "detected": True,
                "confidence": "high",
                "status": "detected",
                "source_url": "https://ager.ua/uk/",
                "evidence": [
                    {"kind": "text", "value": "+3800000000", "source_url": "https://ager.ua/uk/"},
                ],
            },
            {
                "key": "support_email",
                "category": "support",
                "detected": True,
                "confidence": "high",
                "status": "detected",
                "source_url": "https://ager.ua/uk/",
                "evidence": [
                    {"kind": "text", "value": "shop@ager.ua", "source_url": "https://ager.ua/uk/"},
                ],
            },
        ],
        "metadata": {"total": 3, "detected": 3, "not_detected": 0, "unknown": 0},
    }


def _page_data() -> dict:
    return {
        "requested_url": "https://ager.ua/uk/",
        "final_url": "https://ager.ua/uk/",
        "status_code": 200,
        "content_type": "text/html; charset=utf-8",
        "title": "Інтернет-магазин одягу AGER",
        "meta_description": "Доставка по всій Україні",
        "canonical_url": "https://ager.ua/uk/",
        "h1": ["Нові надходження"],
        "h2": ["Жінкам"],
        "visible_text": "Інтернет-магазин одягу AGER. Доставка по всій Україні. " * 12,
        "internal_links": ["https://ager.ua/uk/women/zhenskie-bluzy/"],
        "external_links": [],
    }


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(name="AGER", domain="ager.ua", website="https://ager.ua", country="UA")


@pytest.fixture
def lead(company: Company) -> Lead:
    return Lead.objects.create(company=company, status=Lead.Status.NEW)


@pytest.fixture
def research(company: Company) -> CompanyResearch:
    return CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://ager.ua/uk/",
        final_url="https://ager.ua/uk/",
        page_data=_page_data(),
        signals=_signals_payload(),
    )


def _payload(lead: Lead, research: CompanyResearch) -> QualificationAnalysisPayload:
    return QualificationAnalysisPayload(
        lead_id=lead.id,
        company_id=lead.company_id,
        company_research_id=research.id,
        ai_score=74,
        confidence=Decimal("0.680"),
        reason="AI reasoning summary.",
        opportunities=[{"title": "Opp 1", "category": "order_processing", "evidence_ids": ["signal:1"]}],
        evidence={
            "company_research_id": research.id,
            "source": {"company_research_id": research.id, "company_id": lead.company_id, "lead_id": lead.id},
            "resolved_evidence": {"signal:1": [{"id": "signal:1", "kind": "signal"}]},
            "evidence_registry": [{"id": "signal:1", "kind": "signal"}],
            "manual_review": {"required": True, "reasons": ["Need human check"]},
            "warnings": ["homepage_only"],
        },
        manual_review_required=True,
        manual_review_reasons=["Need human check"],
        warnings=["homepage_only"],
        provider="gemini",
        model="gemini-3.5-flash-lite",
        prompt_version="qualification-gemini-v1",
    )


def test_pipeline_success_calls_services_once_and_returns_unified_result(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _payload(lead, research)
    analysis = SimpleNamespace(id=999, ai_score=74, deterministic_score=22, final_score=74, ai_provider="gemini", ai_model="gemini-3.5-flash-lite", prompt_version="qualification-gemini-v1")

    qualify_mock = Mock(return_value=payload)
    persist_mock = Mock(return_value=analysis)
    monkeypatch.setattr("integrations.qualification.orchestration.run_gemini_qualification", qualify_mock)
    monkeypatch.setattr("integrations.qualification.orchestration.persist_qualification_analysis", persist_mock)

    result = run_qualification_pipeline(lead=lead, company_research=research, provider="provider-sentinel")

    qualify_mock.assert_called_once_with(
        company=lead.company,
        company_research=research,
        lead=lead,
        provider="provider-sentinel",
    )
    persist_mock.assert_called_once_with(lead=lead, company_research=research, payload=payload)

    assert result.status == QualificationPipelineStatus.COMPLETED
    assert result.failure_category is None
    assert result.error_message is None
    assert result.lead_id == lead.id
    assert result.company_id == lead.company_id
    assert result.company_research_id == research.id
    assert result.analysis_id == 999
    assert result.ai_score == 74
    assert result.deterministic_score == 22
    assert result.final_score == 74
    assert result.manual_review_required is True
    assert result.manual_review_reasons == ("Need human check",)
    assert result.warnings == ("homepage_only",)
    assert result.provider == "gemini"
    assert result.model == "gemini-3.5-flash-lite"
    assert result.prompt_version == "qualification-gemini-v1"
    assert isinstance(result.duration_ms, int)
    assert result.duration_ms >= 0


@pytest.mark.parametrize("status", [
    CompanyResearch.Status.FAILED,
    CompanyResearch.Status.BLOCKED,
    CompanyResearch.Status.UNSUPPORTED,
])
def test_pipeline_rejects_ineligible_research_before_gemini(
    lead: Lead, research: CompanyResearch, status: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    research.status = status
    research.save(update_fields=["status"])

    qualify_mock = Mock()
    persist_mock = Mock()
    monkeypatch.setattr("integrations.qualification.orchestration.run_gemini_qualification", qualify_mock)
    monkeypatch.setattr("integrations.qualification.orchestration.persist_qualification_analysis", persist_mock)

    result = run_qualification_pipeline(lead=lead, company_research=research)

    qualify_mock.assert_not_called()
    persist_mock.assert_not_called()
    assert result.status == QualificationPipelineStatus.INELIGIBLE
    assert result.failure_category == QualificationFailureCategory.INELIGIBLE_RESEARCH_STATUS
    assert result.analysis_id is None
    assert LeadAnalysis.objects.count() == 0
    lead.refresh_from_db()
    assert lead.score is None
    assert lead.qualification_reason is None
    assert lead.status == Lead.Status.NEW
    assert lead.qualified_at is None


def test_pipeline_rejects_identity_mismatch_before_gemini(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    other_company = Company.objects.create(name="Other", domain="other.example", website="https://other.example")
    other_research = CompanyResearch.objects.create(company=other_company, status=CompanyResearch.Status.SUCCESS)

    qualify_mock = Mock()
    persist_mock = Mock()
    monkeypatch.setattr("integrations.qualification.orchestration.run_gemini_qualification", qualify_mock)
    monkeypatch.setattr("integrations.qualification.orchestration.persist_qualification_analysis", persist_mock)

    result = run_qualification_pipeline(lead=lead, company_research=other_research)

    qualify_mock.assert_not_called()
    persist_mock.assert_not_called()
    assert result.status == QualificationPipelineStatus.FAILED
    assert result.failure_category == QualificationFailureCategory.INVALID_INPUT
    assert result.analysis_id is None
    assert LeadAnalysis.objects.count() == 0


@pytest.mark.parametrize("exc,category", [
    (QualificationProviderConfigError("missing key"), QualificationFailureCategory.PROVIDER_CONFIG),
    (QualificationProviderAuthError("bad auth"), QualificationFailureCategory.PROVIDER_AUTH),
    (QualificationProviderQuotaError("quota"), QualificationFailureCategory.PROVIDER_QUOTA),
    (QualificationProviderTimeoutError("timeout"), QualificationFailureCategory.PROVIDER_TIMEOUT),
    (QualificationProviderNetworkError("network"), QualificationFailureCategory.PROVIDER_NETWORK),
    (QualificationProviderResponseError("bad json"), QualificationFailureCategory.PROVIDER_RESPONSE),
    (QualificationSemanticError("semantic"), QualificationFailureCategory.SEMANTIC_VALIDATION),
])
def test_pipeline_classifies_provider_and_validation_failures(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch, exc: Exception, category: str
) -> None:
    monkeypatch.setattr("integrations.qualification.orchestration.run_gemini_qualification", Mock(side_effect=exc))
    persist_mock = Mock()
    monkeypatch.setattr("integrations.qualification.orchestration.persist_qualification_analysis", persist_mock)

    result = run_qualification_pipeline(lead=lead, company_research=research)

    persist_mock.assert_not_called()
    assert result.status == QualificationPipelineStatus.FAILED
    assert result.failure_category == category
    assert result.analysis_id is None
    assert result.error_message
    assert "API key" not in (result.error_message or "")


def test_pipeline_persistence_failure_after_successful_qualification(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _payload(lead, research)
    qualify_mock = Mock(return_value=payload)
    persist_mock = Mock(side_effect=QualificationPersistenceError("db write failed"))
    monkeypatch.setattr("integrations.qualification.orchestration.run_gemini_qualification", qualify_mock)
    monkeypatch.setattr("integrations.qualification.orchestration.persist_qualification_analysis", persist_mock)

    result = run_qualification_pipeline(lead=lead, company_research=research)

    qualify_mock.assert_called_once()
    persist_mock.assert_called_once()
    assert result.status == QualificationPipelineStatus.FAILED
    assert result.failure_category == QualificationFailureCategory.PERSISTENCE
    assert result.analysis_id is None
    # Safe qualification-stage metadata preserved, but no false persisted-success.
    assert result.ai_score == 74
    assert result.manual_review_required is True
    assert result.warnings == ("homepage_only",)
    assert result.provider == "gemini"
    assert result.model == "gemini-3.5-flash-lite"
    assert LeadAnalysis.objects.count() == 0
    lead.refresh_from_db()
    assert lead.score is None
    assert lead.qualification_reason is None


def test_pipeline_deterministic_scoring_failure_during_persistence_is_classified(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _payload(lead, research)
    monkeypatch.setattr("integrations.qualification.orchestration.run_gemini_qualification", Mock(return_value=payload))
    # Simulate scoring failure surfaced from persistence (scoring raises QualificationInputError).
    from integrations.qualification.exceptions import QualificationInputError

    monkeypatch.setattr(
        "integrations.qualification.orchestration.persist_qualification_analysis",
        Mock(side_effect=QualificationInputError("deterministic scoring failed")),
    )

    result = run_qualification_pipeline(lead=lead, company_research=research)

    assert result.status == QualificationPipelineStatus.FAILED
    assert result.failure_category == QualificationFailureCategory.DETERMINISTIC_SCORING
    assert result.analysis_id is None
    assert LeadAnalysis.objects.count() == 0


def test_pipeline_unexpected_exception_returns_failed_result(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("integrations.qualification.orchestration.run_gemini_qualification", Mock(side_effect=RuntimeError("boom")))

    result = run_qualification_pipeline(lead=lead, company_research=research)

    assert result.status == QualificationPipelineStatus.FAILED
    assert result.failure_category == QualificationFailureCategory.UNEXPECTED
    assert result.analysis_id is None


def test_pipeline_does_not_change_lead_status_or_qualified_at_on_success_path_mocked(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Use real persistence path to verify side effects.
    payload = _payload(lead, research)
    monkeypatch.setattr("integrations.qualification.orchestration.run_gemini_qualification", Mock(return_value=payload))
    lead.status = Lead.Status.NEW
    lead.qualified_at = None
    lead.save(update_fields=["status", "qualified_at"])

    result = run_qualification_pipeline(lead=lead, company_research=research)

    assert result.status == QualificationPipelineStatus.COMPLETED
    assert result.analysis_id is not None
    lead.refresh_from_db()
    assert lead.status == Lead.Status.NEW
    assert lead.qualified_at is None
    assert lead.score == 74
    assert lead.qualification_reason == "AI reasoning summary."


def test_pipeline_does_not_change_company_research_status(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _payload(lead, research)
    monkeypatch.setattr("integrations.qualification.orchestration.run_gemini_qualification", Mock(return_value=payload))

    result = run_qualification_pipeline(lead=lead, company_research=research)

    assert result.status == QualificationPipelineStatus.COMPLETED
    research.refresh_from_db()
    assert research.status == CompanyResearch.Status.SUCCESS


def test_pipeline_does_not_pick_latest_research_implicitly(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Newer eligible research exists; orchestration must use the exact one passed.
    newer = CompanyResearch.objects.create(
        company=lead.company,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://newer.example",
        final_url="https://newer.example",
        page_data=_page_data(),
        signals=_signals_payload(),
    )
    payload = _payload(lead, research)
    qualify_mock = Mock(return_value=payload)
    monkeypatch.setattr("integrations.qualification.orchestration.run_gemini_qualification", qualify_mock)
    monkeypatch.setattr(
        "integrations.qualification.orchestration.persist_qualification_analysis",
        Mock(return_value=SimpleNamespace(id=1, ai_score=74, deterministic_score=1, final_score=74, ai_provider="gemini", ai_model="m", prompt_version="v")),
    )

    result = run_qualification_pipeline(lead=lead, company_research=research)

    assert result.company_research_id == research.id
    assert result.company_research_id != newer.id
    called_research = qualify_mock.call_args.kwargs["company_research"]
    assert called_research.id == research.id
