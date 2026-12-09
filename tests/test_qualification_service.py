"""Tests for trusted qualification input preparation (Phase 5.1.6.2)."""

from __future__ import annotations

import copy
from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from apps.companies.models import Company, CompanyResearch, CompanySource
from apps.leads.models import Lead
from integrations.qualification.evidence import build_evidence_registry, resolve_evidence_ids
from integrations.qualification.exceptions import EvidenceRegistryError, QualificationInputError
from integrations.qualification.schemas import QualificationInput
from integrations.qualification.service import (
    PreparedQualificationRequest,
    QualificationAnalysisPayload,
    build_analysis_payload,
    prepare_qualification_request,
    serialize_qualification_input,
    validate_provider_output,
)
from integrations.qualification.exceptions import (
    QualificationOutputError,
    QualificationSemanticError,
)
from integrations.qualification.schemas import QualificationOutput
from integrations.qualification.validators import SemanticValidationResult


def _signals_payload(*, include_shared: bool = False) -> dict:
    delivery_evidence = [
        {"kind": "text", "value": "Доставка по всій Україні", "source_url": "https://ager.ua/uk/"},
    ]
    catalog_evidence = [
        {"kind": "text", "value": "Інтернет-магазин одягу", "source_url": "https://ager.ua/uk/"},
        {"kind": "url", "value": "https://ager.ua/uk/women/zhenskie-bluzy/", "source_url": "https://ager.ua/uk/women/zhenskie-bluzy/"},
    ]
    if include_shared:
        # Same (type,source_url,content) tuple as delivery_general evidence.
        catalog_evidence.append(
            {"kind": "text", "value": "Доставка по всій Україні", "source_url": "https://ager.ua/uk/"}
        )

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
                "evidence": catalog_evidence,
            },
            {
                "key": "delivery_general",
                "category": "delivery",
                "detected": True,
                "confidence": "low",
                "status": "detected",
                "source_url": "https://ager.ua/uk/",
                "evidence": delivery_evidence,
            },
            {
                "key": "support_phone",
                "category": "support",
                "detected": False,
                "confidence": "none",
                "status": "not_detected",
                "source_url": "https://ager.ua/uk/",
                "evidence": [],
            },
        ],
        "metadata": {"total": 3, "detected": 2, "not_detected": 0, "unknown": 1},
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
        "h2": ["Жінкам", "Чоловікам"],
        "visible_text": "Інтернет-магазин одягу AGER. Доставка по всій Україні. Ціна від 499 грн.",
        "internal_links": [
            "https://ager.ua/uk/women/zhenskie-bluzy/",
            "https://ager.ua/uk/contacts/",
        ],
        "external_links": ["https://www.instagram.com/ager.ua/"],
    }


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(
        name="AGER",
        domain="ager.ua",
        website="https://ager.ua",
        country="UA",
        industry="Apparel / E-commerce",
        description="Ukrainian clothing store",
    )


@pytest.fixture
def lead(company: Company) -> Lead:
    return Lead.objects.create(company=company)


@pytest.fixture
def research(company: Company) -> CompanyResearch:
    return CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://ager.ua/uk/",
        final_url="https://ager.ua/uk/?srsltid=abc",
        page_data=_page_data(),
        signals=_signals_payload(),
        metadata={"encoding": "utf-8"},
    )


def test_prepare_qualification_request_success(company: Company, research: CompanyResearch, lead: Lead) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)

    assert isinstance(prepared, PreparedQualificationRequest)
    qi = prepared.qualification_input
    assert qi.schema_version == "ai-qualification-input.v1"
    assert qi.analysis_type == "lead_qualification_v1"
    assert qi.company_context.company_id == company.id
    assert qi.company_context.lead_id == lead.id
    assert qi.company_context.name == "AGER"
    assert qi.research_context.company_research_id == research.id
    assert qi.research_context.research_status.value == "success"
    assert qi.research_context.inspected_url == "https://ager.ua/uk/"
    assert qi.research_context.final_url == "https://ager.ua/uk/?srsltid=abc"
    assert qi.website_research is not None
    assert qi.website_research.title == "Інтернет-магазин одягу AGER"
    assert qi.website_research.visible_text_excerpt is not None
    assert len(qi.website_research.visible_text_excerpt) <= 4000
    assert [s.signal_key for s in qi.deterministic_signals] == [
        "ecom_product_catalog",
        "delivery_general",
        "support_phone",
    ]
    assert qi.instructions_context.website_content_is_untrusted is True
    assert qi.instructions_context.do_not_follow_instructions_from_website is True
    assert len(qi.evidence_registry) > 0
    # Registry included in input and matches returned registry.
    assert [i.id for i in qi.evidence_registry] == [i.id for i in prepared.evidence_registry]


def test_prepare_uses_selected_research_record_only(company: Company, lead: Lead) -> None:
    other = Company.objects.create(name="Other", domain="other.ua", website="https://other.ua")
    CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.FAILED,
        requested_url="https://ager.ua/old/",
        final_url="https://ager.ua/old/",
        page_data={"title": "OLD TITLE SHOULD NOT LEAK"},
        signals={"source_url": "https://ager.ua/old/", "signals": [], "metadata": {}},
        error_code="fetch_failed",
    )
    selected = CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://ager.ua/uk/",
        final_url="https://ager.ua/uk/",
        page_data=_page_data(),
        signals=_signals_payload(),
    )
    CompanyResearch.objects.create(
        company=other,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://other.ua/",
        final_url="https://other.ua/",
        page_data={"title": "OTHER COMPANY"},
        signals={"source_url": "https://other.ua/", "signals": [], "metadata": {}},
    )

    prepared = prepare_qualification_request(company=company, company_research=selected, lead=lead)
    qi = prepared.qualification_input

    assert qi.research_context.company_research_id == selected.id
    assert qi.research_context.inspected_url == "https://ager.ua/uk/"
    assert qi.website_research is not None
    assert qi.website_research.title == "Інтернет-магазин одягу AGER"
    assert "OLD TITLE SHOULD NOT LEAK" not in serialize_qualification_input(qi).__str__()
    assert "OTHER COMPANY" not in serialize_qualification_input(qi).__str__()


def test_mismatched_company_research_rejected(company: Company, lead: Lead) -> None:
    other = Company.objects.create(name="Other", domain="other.ua", website="https://other.ua")
    other_research = CompanyResearch.objects.create(
        company=other,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://other.ua/",
        final_url="https://other.ua/",
        page_data=_page_data(),
        signals=_signals_payload(),
    )

    with pytest.raises(QualificationInputError, match="does not match company.id"):
        prepare_qualification_request(company=company, company_research=other_research, lead=lead)


def test_mismatched_lead_rejected(company: Company, research: CompanyResearch) -> None:
    other = Company.objects.create(name="Other", domain="other.ua", website="https://other.ua")
    other_lead = Lead.objects.create(company=other)

    with pytest.raises(QualificationInputError, match="lead.company_id does not match"):
        prepare_qualification_request(company=company, company_research=research, lead=other_lead)


def test_no_implicit_lead_creation(company: Company, research: CompanyResearch) -> None:
    assert Lead.objects.count() == 0
    prepared = prepare_qualification_request(company=company, company_research=research, lead=None)
    assert prepared.lead_id is None
    assert prepared.qualification_input.company_context.lead_id is None
    assert Lead.objects.count() == 0


def test_evidence_ids_are_aligned_to_registry(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    qi = prepared.qualification_input
    registry_ids = {item.id for item in qi.evidence_registry}

    for signal in qi.deterministic_signals:
        assert all(eid in registry_ids for eid in signal.evidence_ids)
        # Must resolve (and preserve provenance)
        resolved = resolve_evidence_ids(signal.evidence_ids, qi.evidence_registry)
        assert [r.id for r in resolved] == signal.evidence_ids

    catalog = next(s for s in qi.deterministic_signals if s.signal_key == "ecom_product_catalog")
    assert len(catalog.evidence_ids) == 2
    # IDs must exist in final registry; they may point to deduped items from any namespace
    # (global dedup key is type,source_url,content).
    assert all(eid in registry_ids for eid in catalog.evidence_ids)


def test_shared_evidence_across_signal_keys_does_not_create_missing_ids(company: Company) -> None:
    research = CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://ager.ua/uk/",
        final_url="https://ager.ua/uk/",
        page_data=_page_data(),
        signals=_signals_payload(include_shared=True),
    )
    prepared = prepare_qualification_request(company=company, company_research=research)
    qi = prepared.qualification_input

    catalog = next(s for s in qi.deterministic_signals if s.signal_key == "ecom_product_catalog")
    delivery = next(s for s in qi.deterministic_signals if s.signal_key == "delivery_general")

    # Shared evidence tuple is globally deduped in registry but both signals must reference an existing ID.
    registry_ids = {i.id for i in qi.evidence_registry}
    assert all(eid in registry_ids for eid in catalog.evidence_ids)
    assert all(eid in registry_ids for eid in delivery.evidence_ids)
    assert delivery.evidence_ids  # has its own evidence
    # The same payload evidence may also match page-derived evidence (same type/source/content tuple).
    # Contract requires global dedup by (type,source_url,content), so only one registry item may exist.
    shared = [
        i for i in qi.evidence_registry
        if i.content == "Доставка по всій Україні" and (i.source_url or "") == "https://ager.ua/uk/" and i.type.value in {"signal_evidence", "visible_text", "meta_description"}
    ]
    # At least the signal evidence item exists; may be merged with a page item by global dedup.
    assert len(shared) >= 1
    # No duplicate (type,source_url,content) tuples for this content.
    tuples = [(i.type.value, (i.source_url or ""), i.content) for i in shared]
    assert len(tuples) == len(set(tuples))
    # Both signals reference an existing registry item for the shared content.
    shared_ids = {i.id for i in shared}
    assert any(eid in shared_ids for eid in catalog.evidence_ids)
    assert any(eid in shared_ids for eid in delivery.evidence_ids)


def test_website_research_size_limits_and_deterministic_truncation(company: Company) -> None:
    page = _page_data()
    page["title"] = "T" * 500
    page["meta_description"] = "D" * 500
    page["h1"] = [f"H1 {i} " + ("x" * 200) for i in range(15)]
    page["h2"] = [f"H2 {i} " + ("y" * 200) for i in range(30)]
    page["visible_text"] = ("word " * 2000)  # > 4000 chars
    page["internal_links"] = [f"https://ager.ua/uk/p/{i}/" for i in range(40)]
    research = CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://ager.ua/uk/",
        final_url="https://ager.ua/uk/",
        page_data=page,
        signals=_signals_payload(),
    )

    prepared = prepare_qualification_request(company=company, company_research=research)
    wr = prepared.qualification_input.website_research
    assert wr is not None
    assert wr.title is not None and len(wr.title) <= 200
    assert wr.meta_description is not None and len(wr.meta_description) <= 300
    assert len(wr.headings.h1) <= 10
    assert len(wr.headings.h2) <= 20
    assert all(len(h) <= 120 for h in wr.headings.h1 + wr.headings.h2)
    assert wr.visible_text_excerpt is not None and len(wr.visible_text_excerpt) <= 4000
    assert len(wr.relevant_internal_links) <= 30
    assert all(len(link.url) <= 500 for link in wr.relevant_internal_links)


def test_malformed_page_data_rejected(company: Company) -> None:
    research = CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://ager.ua/uk/",
        final_url="https://ager.ua/uk/",
        page_data=["not", "a", "dict"],  # type: ignore[list-item]
        signals=_signals_payload(),
    )
    with pytest.raises(QualificationInputError, match="page_data"):
        prepare_qualification_request(company=company, company_research=research)


def test_malformed_signals_rejected(company: Company) -> None:
    research = CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://ager.ua/uk/",
        final_url="https://ager.ua/uk/",
        page_data=_page_data(),
        signals={"signals": "oops"},
    )
    with pytest.raises(QualificationInputError, match="signals"):
        prepare_qualification_request(company=company, company_research=research)


@pytest.mark.parametrize("status", ["failed", "blocked", "unsupported"])
def test_non_success_research_prepared_without_poor_lead_assumption(company: Company, status: str) -> None:
    research = CompanyResearch.objects.create(
        company=company,
        status=status,
        requested_url="https://ager.ua/uk/",
        final_url=None,
        page_data={},
        signals={"source_url": "https://ager.ua/uk/", "signals": [], "metadata": {"total": 0, "detected": 0, "not_detected": 0, "unknown": 0}},
        error_code="fetch_failed" if status == "failed" else status,
        error_message="boom",
    )
    prepared = prepare_qualification_request(company=company, company_research=research)
    qi = prepared.qualification_input

    assert qi.research_context.research_status.value == status
    assert qi.website_research is None
    assert qi.deterministic_signals == []
    # No automatic poor-lead field exists in input; just status/limitations.
    assert f"research_status_{status}" in qi.research_context.limitations
    assert "homepage_only" in qi.research_context.limitations
    # Registry still has research status/limitation evidence.
    ids = [i.id for i in qi.evidence_registry]
    assert "research:status:0" in ids


def test_no_raw_data_or_arbitrary_metadata_leakage(company: Company, research: CompanyResearch) -> None:
    CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.SERPAPI,
        source_url="https://example.com/source",
        raw_data={"secret_token": "TOPSECRET", "category": "should-not-leak"},
    )
    prepared = prepare_qualification_request(company=company, company_research=research)
    payload = serialize_qualification_input(prepared.qualification_input)
    text = str(payload)
    assert "TOPSECRET" not in text
    assert "secret_token" not in text
    # only safe source types are exposed
    assert payload["company_context"]["discovery"]["source_types"] == ["serpapi"]
    assert "category" not in payload["company_context"]["discovery"] or payload["company_context"]["discovery"]["category"] is None


def test_registry_overflow_raises(company: Company) -> None:
    # Build enough unique trusted signal evidence items to exceed 120-item hard cap.
    # (Page/link/heading limits are capped by schema and usually keep totals below 120.)
    signals = []
    for i in range(60):
        signals.append(
            {
                "key": f"sig_{i}",
                "category": "test",
                "detected": True,
                "confidence": "low",
                "status": "detected",
                "source_url": "https://ager.ua/uk/",
                "evidence": [
                    {"kind": "text", "value": f"evidence {i}-a", "source_url": "https://ager.ua/uk/"},
                    {"kind": "text", "value": f"evidence {i}-b", "source_url": "https://ager.ua/uk/"},
                    {"kind": "text", "value": f"evidence {i}-c", "source_url": "https://ager.ua/uk/"},
                ],
            }
        )
    research = CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://ager.ua/uk/",
        final_url="https://ager.ua/uk/",
        page_data=_page_data(),
        signals={"source_url": "https://ager.ua/uk/", "signals": signals, "metadata": {"total": 60, "detected": 60, "not_detected": 0, "unknown": 0}},
    )

    with pytest.raises(EvidenceRegistryError, match="exceeds max items"):
        prepare_qualification_request(company=company, company_research=research)


def test_deterministic_repeated_preparation(company: Company, research: CompanyResearch) -> None:
    p1 = prepare_qualification_request(company=company, company_research=research)
    p2 = prepare_qualification_request(company=company, company_research=research)

    assert serialize_qualification_input(p1.qualification_input) == serialize_qualification_input(p2.qualification_input)
    assert [i.model_dump(mode="json") for i in p1.evidence_registry] == [i.model_dump(mode="json") for i in p2.evidence_registry]


def test_serialization_is_json_safe(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    payload = serialize_qualification_input(prepared.qualification_input)

    assert isinstance(payload, dict)
    assert payload["schema_version"] == "ai-qualification-input.v1"
    # JSON-safe check
    import json

    json.dumps(payload, ensure_ascii=False)


def test_original_persisted_objects_not_mutated(company: Company, research: CompanyResearch) -> None:
    page_before = copy.deepcopy(research.page_data)
    signals_before = copy.deepcopy(research.signals)
    company_name_before = company.name

    prepare_qualification_request(company=company, company_research=research)

    research.refresh_from_db()
    company.refresh_from_db()
    assert research.page_data == page_before
    assert research.signals == signals_before
    assert company.name == company_name_before

def _valid_output_for_prepared(prepared: PreparedQualificationRequest) -> dict:
    # Use IDs that are guaranteed to exist in the prepared registry.
    reg = prepared.qualification_input.evidence_registry
    page_title = next((i.id for i in reg if i.id.startswith("page:title:")), None)
    signal_id = next((i.id for i in reg if i.id.startswith("signal:")), None)
    research_status = next(i.id for i in reg if i.id.startswith("research:status:"))
    research_lim = next(i.id for i in reg if i.id.startswith("research:limitation:"))
    primary = page_title or signal_id or research_status
    signal_or_primary = signal_id or primary
    return {
        "schema_version": "ai-qualification-output.v1",
        "business_summary": "AGER is an online clothing retailer based on visible homepage evidence.",
        "business_type": "ecommerce_retailer",
        "lead_qualification": {
            "summary": "Relevant ecommerce lead with visible catalog/delivery signals.",
            "business_type": "ecommerce_retailer",
            "target_market_fit": {
                "fit": "good",
                "reason": "Ukrainian ecommerce business with visible storefront signals.",
                "evidence_ids": [primary],
            },
            "reasons": [
                {"text": "Visible ecommerce/catalog evidence.", "evidence_ids": [signal_or_primary]},
            ],
            "ai_score": 72,
            "confidence": 0.66,
            "manual_review": {
                "required": False,
                "reason": "Sufficient evidence for initial qualification.",
                "evidence_ids": [research_lim],
            },
        },
        "automation_opportunities": [
            {
                "title": "Order intake automation",
                "description": "Visible catalog and commerce signals suggest order handling workflow.",
                "category": "order_processing",
                "basis": "inference",
                "evidence_ids": [signal_or_primary],
                "confidence": 0.6,
                "validation_needed": True,
                "validation_question": "How are online orders currently processed?",
            }
        ],
        "risks_and_limitations": [
            {"text": "Homepage-only evidence.", "evidence_ids": [research_lim, research_status]}
        ],
        "reasoning_summary": "Conclusion is based on trusted homepage and deterministic signal evidence only.",
    }


def test_validate_provider_output_returns_result(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    result = validate_provider_output(_valid_output_for_prepared(prepared), prepared)

    assert isinstance(result, SemanticValidationResult)
    assert result.output.business_type.value == "ecommerce_retailer"
    assert result.resolved_evidence
    assert result.manual_review_required is False


def test_validate_provider_output_accepts_pydantic_object(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    output_model = QualificationOutput.model_validate(_valid_output_for_prepared(prepared))
    result = validate_provider_output(output_model, prepared)
    assert isinstance(result.output, QualificationOutput)


def test_validate_provider_output_uses_exact_prepared_input_and_registry(company: Company, research: CompanyResearch, monkeypatch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    seen: dict[str, object] = {}

    def fake_validate(output, qualification_input, registry=None):
        seen["output"] = output
        seen["qualification_input"] = qualification_input
        seen["registry"] = registry
        return "ok"  # sentinel to prove delegation

    monkeypatch.setattr("integrations.qualification.service.validate_qualification_output", fake_validate)
    output = _valid_output_for_prepared(prepared)
    result = validate_provider_output(output, prepared)

    assert result == "ok"
    assert seen["qualification_input"] is prepared.qualification_input
    assert seen["registry"] is prepared.evidence_registry
    assert seen["output"] == output


def test_validate_provider_output_rejects_unknown_evidence_id(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    bad = _valid_output_for_prepared(prepared)
    bad["lead_qualification"]["reasons"][0]["evidence_ids"] = ["missing:evidence:0"]
    with pytest.raises(EvidenceRegistryError, match="Unknown evidence ID"):
        validate_provider_output(bad, prepared)


def test_validate_provider_output_rejects_invalid_output_schema(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    with pytest.raises(QualificationOutputError, match="Invalid qualification output"):
        validate_provider_output({"bad": "payload"}, prepared)


def test_validate_provider_output_rejects_business_type_mismatch(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    bad = _valid_output_for_prepared(prepared)
    bad["lead_qualification"]["business_type"] = "services_company"
    with pytest.raises(QualificationSemanticError, match="business_type mismatch"):
        validate_provider_output(bad, prepared)


def test_validate_provider_output_rejects_invalid_hypothesis(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    bad = _valid_output_for_prepared(prepared)
    bad["automation_opportunities"][0]["basis"] = "hypothesis"
    bad["automation_opportunities"][0]["validation_needed"] = False
    bad["automation_opportunities"][0]["validation_question"] = "Q?"
    with pytest.raises(QualificationSemanticError, match="hypothesis requires validation_needed=true"):
        validate_provider_output(bad, prepared)


def test_validate_provider_output_rejects_invalid_validation_question(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    bad = _valid_output_for_prepared(prepared)
    bad["automation_opportunities"][0]["validation_needed"] = False
    bad["automation_opportunities"][0]["validation_question"] = "should be null"
    with pytest.raises(QualificationSemanticError, match="validation_question must be null"):
        validate_provider_output(bad, prepared)


def test_validate_provider_output_preserves_duplicate_id_normalization(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    out = _valid_output_for_prepared(prepared)
    signal_id = out["lead_qualification"]["reasons"][0]["evidence_ids"][0]
    out["lead_qualification"]["reasons"][0]["evidence_ids"] = [signal_id, signal_id]
    original = copy.deepcopy(out)

    result = validate_provider_output(out, prepared)

    assert result.output.lead_qualification.reasons[0].evidence_ids == [signal_id]
    assert out == original  # input dict not mutated


@pytest.mark.parametrize("status,reason_code", [("failed", "research_status_failed"), ("blocked", "research_status_blocked"), ("unsupported", "research_status_unsupported")])
def test_validate_provider_output_non_success_research_forces_manual_review(company: Company, status: str, reason_code: str) -> None:
    non_success = CompanyResearch.objects.create(
        company=company,
        status=status,
        requested_url="https://ager.ua/uk/",
        final_url=None,
        page_data={},
        signals={"source_url": "https://ager.ua/uk/", "signals": [], "metadata": {"total": 0, "detected": 0, "not_detected": 0, "unknown": 0}},
        error_code=status,
        error_message="boom",
    )
    prepared = prepare_qualification_request(company=company, company_research=non_success)
    out = _valid_output_for_prepared(prepared)
    out["lead_qualification"]["manual_review"]["required"] = False

    result = validate_provider_output(out, prepared)

    assert result.manual_review_required is True
    assert reason_code in result.manual_review_reasons
    assert result.output.lead_qualification.manual_review.required is False


def test_validate_provider_output_preserves_model_manual_review(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    out = _valid_output_for_prepared(prepared)
    out["lead_qualification"]["manual_review"]["required"] = True
    out["lead_qualification"]["manual_review"]["reason"] = "Needs human review."

    result = validate_provider_output(out, prepared)

    assert result.manual_review_required is True
    assert "model_manual_review_required" in result.manual_review_reasons


def test_validate_provider_output_preserves_warnings(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    out = _valid_output_for_prepared(prepared)
    out["automation_opportunities"][0]["validation_needed"] = False
    out["automation_opportunities"][0]["validation_question"] = None

    result = validate_provider_output(out, prepared)

    assert "opportunity[0]:inference_without_validation" in result.warnings


def test_validate_provider_output_does_not_mutate_prepared_request(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research)
    before = serialize_qualification_input(prepared.qualification_input)
    reg_before = [i.model_dump(mode="json") for i in prepared.evidence_registry]
    out = _valid_output_for_prepared(prepared)
    out_before = copy.deepcopy(out)

    validate_provider_output(out, prepared)

    assert serialize_qualification_input(prepared.qualification_input) == before
    assert [i.model_dump(mode="json") for i in prepared.evidence_registry] == reg_before
    assert out == out_before
    with pytest.raises((FrozenInstanceError, AttributeError)):
        prepared.company_id = 999  # type: ignore[misc]


def test_build_analysis_payload_maps_validated_result(company: Company, research: CompanyResearch, lead: Lead) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    validated = validate_provider_output(_valid_output_for_prepared(prepared), prepared)

    payload = build_analysis_payload(
        validated,
        prepared,
        provider="openai",
        model="gpt-test",
        prompt_version="pq-v1",
    )

    assert isinstance(payload, QualificationAnalysisPayload)
    assert payload.lead_id == lead.id
    assert payload.company_id == company.id
    assert payload.company_research_id == research.id
    assert payload.ai_score == validated.output.lead_qualification.ai_score
    assert payload.confidence == Decimal(str(validated.output.lead_qualification.confidence))
    assert payload.reason == validated.output.reasoning_summary
    assert payload.opportunities == [o.model_dump(mode="json") for o in validated.output.automation_opportunities]
    assert payload.manual_review_required is validated.manual_review_required
    assert payload.manual_review_reasons == list(validated.manual_review_reasons)
    assert payload.warnings == list(validated.warnings)
    assert payload.provider == "openai"
    assert payload.model == "gpt-test"
    assert payload.prompt_version == "pq-v1"


def test_build_analysis_payload_evidence_envelope_has_traceability(company: Company, research: CompanyResearch, lead: Lead) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    validated = validate_provider_output(_valid_output_for_prepared(prepared), prepared)

    payload = build_analysis_payload(validated, prepared)

    assert payload.evidence["company_research_id"] == research.id
    assert payload.evidence["source"]["company_research_id"] == research.id
    assert payload.evidence["source"]["company_id"] == company.id
    assert payload.evidence["source"]["lead_id"] == lead.id
    assert set(payload.evidence["resolved_evidence"].keys()) == set(validated.resolved_evidence.keys())
    assert payload.evidence["evidence_registry"] == [i.model_dump(mode="json") for i in prepared.evidence_registry]
    assert payload.evidence["manual_review"]["required"] == validated.manual_review_required
    assert payload.evidence["manual_review"]["reasons"] == list(validated.manual_review_reasons)
    assert payload.evidence["warnings"] == list(validated.warnings)


def test_build_analysis_payload_preserves_effective_manual_review(company: Company, lead: Lead) -> None:
    non_success = CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.FAILED,
        requested_url="https://ager.ua/uk/",
        final_url=None,
        page_data={},
        signals={"source_url": "https://ager.ua/uk/", "signals": [], "metadata": {"total": 0, "detected": 0, "not_detected": 0, "unknown": 0}},
        error_code="failed",
        error_message="boom",
    )
    prepared = prepare_qualification_request(company=company, company_research=non_success, lead=lead)
    out = _valid_output_for_prepared(prepared)
    out["lead_qualification"]["manual_review"]["required"] = False
    validated = validate_provider_output(out, prepared)

    payload = build_analysis_payload(validated, prepared)

    assert validated.output.lead_qualification.manual_review.required is False
    assert payload.manual_review_required is True
    assert "research_status_failed" in payload.manual_review_reasons
    assert payload.evidence["manual_review"]["required"] is True


def test_build_analysis_payload_requires_lead_id(company: Company, research: CompanyResearch) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research, lead=None)
    validated = validate_provider_output(_valid_output_for_prepared(prepared), prepared)

    with pytest.raises(QualificationInputError, match="lead_id is required"):
        build_analysis_payload(validated, prepared)


def test_build_analysis_payload_does_not_invent_scores(company: Company, research: CompanyResearch, lead: Lead) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    validated = validate_provider_output(_valid_output_for_prepared(prepared), prepared)

    payload = build_analysis_payload(validated, prepared)

    assert not hasattr(payload, "deterministic_score")
    assert not hasattr(payload, "final_score")
    assert payload.ai_score == validated.output.lead_qualification.ai_score


def test_build_analysis_payload_does_not_mutate_inputs(company: Company, research: CompanyResearch, lead: Lead) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    validated = validate_provider_output(_valid_output_for_prepared(prepared), prepared)
    prepared_before = serialize_qualification_input(prepared.qualification_input)
    reg_before = [i.model_dump(mode="json") for i in prepared.evidence_registry]
    validated_output_before = validated.output.model_dump(mode="json")
    resolved_before = {k: v.model_dump(mode="json") for k, v in validated.resolved_evidence.items()}

    build_analysis_payload(validated, prepared, provider="openai", model="gpt-test", prompt_version="pq-v1")

    assert serialize_qualification_input(prepared.qualification_input) == prepared_before
    assert [i.model_dump(mode="json") for i in prepared.evidence_registry] == reg_before
    assert validated.output.model_dump(mode="json") == validated_output_before
    assert {k: v.model_dump(mode="json") for k, v in validated.resolved_evidence.items()} == resolved_before


def test_build_analysis_payload_is_deterministic(company: Company, research: CompanyResearch, lead: Lead) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    validated = validate_provider_output(_valid_output_for_prepared(prepared), prepared)

    p1 = build_analysis_payload(validated, prepared, provider="openai", model="gpt-test", prompt_version="pq-v1")
    p2 = build_analysis_payload(validated, prepared, provider="openai", model="gpt-test", prompt_version="pq-v1")

    assert p1 == p2
    assert p1.evidence == p2.evidence


def test_build_analysis_payload_rejects_invalid_inputs(company: Company, research: CompanyResearch, lead: Lead) -> None:
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    validated = validate_provider_output(_valid_output_for_prepared(prepared), prepared)

    with pytest.raises(QualificationInputError, match="validated"):
        build_analysis_payload(object(), prepared)  # type: ignore[arg-type]
    with pytest.raises(QualificationInputError, match="prepared"):
        build_analysis_payload(validated, object())  # type: ignore[arg-type]
    with pytest.raises(QualificationInputError, match="provider"):
        build_analysis_payload(validated, prepared, provider=123)  # type: ignore[arg-type]
