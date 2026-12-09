"""Tests for qualification persistence (Phase 5.4.1)."""

from __future__ import annotations

import copy
from decimal import Decimal

import pytest
from django.db.models.deletion import ProtectedError

from apps.companies.models import Company, CompanyResearch
from apps.leads.models import Lead, LeadAnalysis
from integrations.qualification.exceptions import QualificationPersistenceError
from integrations.qualification.persistence import (
    FINAL_SCORE_POLICY_AI_SCORE_MVP,
    persist_qualification_analysis,
)
from integrations.qualification.scoring import DeterministicScoreResult, calculate_deterministic_score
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
        ],
        "metadata": {"total": 2, "detected": 2, "not_detected": 0, "unknown": 0},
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
        "visible_text": "Інтернет-магазин одягу AGER. Доставка по всій Україні.",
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


def _payload(lead: Lead, research: CompanyResearch, **overrides) -> QualificationAnalysisPayload:
    base = dict(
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
    base.update(overrides)
    return QualificationAnalysisPayload(**base)


def test_persist_qualification_analysis_happy_path_maps_fields(lead: Lead, research: CompanyResearch) -> None:
    payload = _payload(lead, research)

    analysis = persist_qualification_analysis(lead=lead, company_research=research, payload=payload)

    assert isinstance(analysis, LeadAnalysis)
    assert analysis.pk is not None
    assert analysis.lead_id == lead.id
    assert analysis.company_research_id == research.id
    assert analysis.ai_score == 74
    assert analysis.final_score == 74
    assert analysis.confidence == Decimal("0.680")
    assert analysis.reason == "AI reasoning summary."
    assert analysis.opportunities == payload.opportunities
    assert analysis.ai_provider == "gemini"
    assert analysis.ai_model == "gemini-3.5-flash-lite"
    assert analysis.prompt_version == "qualification-gemini-v1"
    assert LeadAnalysis.objects.count() == 1


def test_persist_stores_deterministic_score_and_breakdown(lead: Lead, research: CompanyResearch) -> None:
    payload = _payload(lead, research)
    expected = calculate_deterministic_score(research)

    analysis = persist_qualification_analysis(lead=lead, company_research=research, payload=payload)

    assert analysis.deterministic_score == expected.score
    assert analysis.evidence["deterministic"] == expected.to_dict()
    assert analysis.evidence["final_score_policy"] == FINAL_SCORE_POLICY_AI_SCORE_MVP


def test_persist_preserves_existing_evidence_and_manual_review_and_warnings(lead: Lead, research: CompanyResearch) -> None:
    payload = _payload(lead, research)
    original_evidence = copy.deepcopy(payload.evidence)

    analysis = persist_qualification_analysis(lead=lead, company_research=research, payload=payload)

    for key in ["company_research_id", "source", "resolved_evidence", "evidence_registry", "manual_review", "warnings"]:
        assert analysis.evidence[key] == original_evidence[key]
    assert analysis.evidence["manual_review"]["required"] is True
    assert analysis.evidence["manual_review"]["reasons"] == ["Need human check"]
    assert analysis.evidence["warnings"] == ["homepage_only"]


def test_persist_does_not_mutate_original_payload_evidence(lead: Lead, research: CompanyResearch) -> None:
    payload = _payload(lead, research)
    original = copy.deepcopy(payload.evidence)

    persist_qualification_analysis(lead=lead, company_research=research, payload=payload)

    assert payload.evidence == original
    assert "deterministic" not in payload.evidence
    assert "final_score_policy" not in payload.evidence


def test_persist_updates_only_lead_score_and_reason(lead: Lead, research: CompanyResearch) -> None:
    lead.status = Lead.Status.QUALIFIED
    lead.qualified_at = None
    lead.qualification_reason = "old reason"
    lead.score = 10
    lead.save()
    original_status = lead.status
    original_qualified_at = lead.qualified_at
    original_created_at = lead.created_at

    payload = _payload(lead, research, ai_score=88, reason="New AI reason")
    persist_qualification_analysis(lead=lead, company_research=research, payload=payload)

    lead.refresh_from_db()
    assert lead.score == 88
    assert lead.qualification_reason == "New AI reason"
    assert lead.status == original_status
    assert lead.qualified_at == original_qualified_at
    assert lead.created_at == original_created_at


def test_persist_appends_new_analysis_each_time(lead: Lead, research: CompanyResearch) -> None:
    payload = _payload(lead, research)

    a1 = persist_qualification_analysis(lead=lead, company_research=research, payload=payload)
    a2 = persist_qualification_analysis(lead=lead, company_research=research, payload=payload)

    assert LeadAnalysis.objects.filter(lead=lead).count() == 2
    assert a1.id != a2.id
    assert list(LeadAnalysis.objects.filter(lead=lead).order_by("id").values_list("id", flat=True)) == [a1.id, a2.id]


@pytest.mark.parametrize(
    "mutator,message",
    [
        (lambda l, r, p: p | {"lead_id": 999999}, "payload.lead_id"),
        (lambda l, r, p: p | {"company_id": 999999}, "payload.company_id"),
        (lambda l, r, p: p | {"company_research_id": 999999}, "payload.company_research_id"),
    ],
)
def test_persist_rejects_identity_mismatches_without_writes(
    lead: Lead, research: CompanyResearch, mutator, message: str
) -> None:
    from dataclasses import asdict
    base = _payload(lead, research)
    bad = QualificationAnalysisPayload(**mutator(lead, research, asdict(base)))

    with pytest.raises(QualificationPersistenceError, match=message):
        persist_qualification_analysis(lead=lead, company_research=research, payload=bad)

    assert LeadAnalysis.objects.count() == 0
    lead.refresh_from_db()
    assert lead.score is None
    assert lead.qualification_reason is None


def test_persist_rejects_mismatched_research_company_without_writes(lead: Lead, research: CompanyResearch) -> None:
    other_company = Company.objects.create(name="Other", domain="other.example", website="https://other.example")
    other_research = CompanyResearch.objects.create(company=other_company, status=CompanyResearch.Status.SUCCESS)
    payload = _payload(lead, research)

    with pytest.raises(QualificationPersistenceError, match="company_research.company_id"):
        persist_qualification_analysis(lead=lead, company_research=other_research, payload=payload)

    assert LeadAnalysis.objects.count() == 0


def test_persist_rejects_mismatched_lead_company_without_writes(lead: Lead, research: CompanyResearch) -> None:
    other_company = Company.objects.create(name="Other2", domain="other2.example", website="https://other2.example")
    other_lead = Lead.objects.create(company=other_company)
    payload = _payload(lead, research)

    with pytest.raises(QualificationPersistenceError, match="payload.lead_id does not match lead.id."):
        persist_qualification_analysis(lead=other_lead, company_research=research, payload=payload)

    assert LeadAnalysis.objects.count() == 0


def test_persist_rejects_wrong_types() -> None:
    with pytest.raises(QualificationPersistenceError, match="lead must be a Lead instance"):
        persist_qualification_analysis(lead=object(), company_research=object(), payload=object())


def test_persist_deterministic_scoring_failure_causes_no_partial_writes(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _payload(lead, research)

    def boom(_research):
        raise RuntimeError("scoring failed")

    monkeypatch.setattr("integrations.qualification.persistence.calculate_deterministic_score", boom)

    with pytest.raises(RuntimeError, match="scoring failed"):
        persist_qualification_analysis(lead=lead, company_research=research, payload=payload)

    assert LeadAnalysis.objects.count() == 0
    lead.refresh_from_db()
    assert lead.score is None
    assert lead.qualification_reason is None


def test_persist_failure_after_analysis_create_rolls_back_all_writes(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _payload(lead, research)
    original_save = Lead.save

    def failing_save(self, *args, **kwargs):
        if self.pk == lead.pk and kwargs.get("update_fields") == ["score", "qualification_reason", "updated_at"]:
            raise RuntimeError("lead save failed")
        return original_save(self, *args, **kwargs)

    monkeypatch.setattr(Lead, "save", failing_save)

    with pytest.raises(RuntimeError, match="lead save failed"):
        persist_qualification_analysis(lead=lead, company_research=research, payload=payload)

    assert LeadAnalysis.objects.count() == 0
    lead.refresh_from_db()
    assert lead.score is None
    assert lead.qualification_reason is None
    assert lead.status == Lead.Status.NEW
    assert lead.qualified_at is None


def test_persist_failure_during_lead_snapshot_update_rolls_back_new_analysis(
    lead: Lead, research: CompanyResearch, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Same transactional guarantee, explicit scenario name per requirements.
    payload = _payload(lead, research)

    def failing_save(self, *args, **kwargs):
        if isinstance(self, Lead) and self.pk == lead.pk:
            raise RuntimeError("snapshot update failed")
        return super(Lead, self).save(*args, **kwargs)

    monkeypatch.setattr(Lead, "save", failing_save)

    with pytest.raises(RuntimeError, match="snapshot update failed"):
        persist_qualification_analysis(lead=lead, company_research=research, payload=payload)

    assert LeadAnalysis.objects.count() == 0


def test_legacy_leadanalysis_without_company_research_remains_valid(lead: Lead) -> None:
    analysis = LeadAnalysis.objects.create(
        lead=lead,
        company_research=None,
        final_score=50,
        reason="legacy",
        opportunities=[],
        evidence={},
    )

    assert analysis.company_research_id is None
    assert LeadAnalysis.objects.get(pk=analysis.pk).company_research is None


def test_company_research_delete_is_protected_when_referenced(lead: Lead, research: CompanyResearch) -> None:
    payload = _payload(lead, research)
    persist_qualification_analysis(lead=lead, company_research=research, payload=payload)

    with pytest.raises(ProtectedError):
        research.delete()

    assert LeadAnalysis.objects.count() == 1
