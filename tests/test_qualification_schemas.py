"""Tests for AI qualification Pydantic contract schemas (Phase 5.1.3)."""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from integrations.qualification.schemas import (
    AutomationOpportunity,
    BusinessType,
    CompanyContext,
    DeterministicSignalInput,
    EvidenceOrigin,
    EvidenceRegistryItem,
    EvidenceType,
    LeadQualification,
    ManualReview,
    OpportunityBasis,
    OpportunityCategory,
    QualificationInput,
    QualificationOutput,
    QualificationReason,
    ResearchContext,
    ResearchStatus,
    RiskOrLimitation,
    SignalConfidence,
    SignalStatus,
    TargetMarketFit,
    TargetMarketFitValue,
    WebsiteResearchContext,
    WebsiteResearchHeadings,
)


def _registry_item(**overrides):
    data = {
        "id": "page:title:0",
        "source_url": "https://ager.ua/uk/",
        "type": EvidenceType.PAGE_TITLE,
        "content": "Інтернет-магазин одягу AGER",
        "origin": EvidenceOrigin.PAGE_FIELD,
    }
    data.update(overrides)
    return data


def _minimal_input_dict() -> dict:
    return {
        "schema_version": "ai-qualification-input.v1",
        "analysis_type": "lead_qualification_v1",
        "company_context": {"name": "AGER"},
        "research_context": {"research_status": "success"},
    }


def _complete_input_dict() -> dict:
    return {
        "schema_version": "ai-qualification-input.v1",
        "analysis_type": "lead_qualification_v1",
        "company_context": {
            "company_id": 123,
            "lead_id": 456,
            "name": "AGER",
            "domain": "ager.ua",
            "website": "https://ager.ua",
            "country": "UA",
            "industry": "Apparel / E-commerce",
            "description": "Ukrainian online clothing store",
            "discovery": {
                "category": "ecommerce_ua",
                "query": "internet-magazin odyagu ukraine",
                "source_types": ["serpapi"],
            },
        },
        "website_research": {
            "title": "Інтернет-магазин одягу AGER",
            "meta_description": "Магазин одягу ... Доставка по всій Україні ...",
            "headings": {"h1": ["Нові надходження"], "h2": ["Жінкам", "Чоловікам", "Новини"]},
            "visible_text_excerpt": "Інтернет-магазин ... Доставка по всій Україні ... Оплата ...",
            "relevant_internal_links": [
                {"url": "https://ager.ua/uk/women/zhenskie-bluzy/", "label_hint": "category"},
                {"url": "https://ager.ua/uk/contacts/", "label_hint": "contacts"},
            ],
        },
        "deterministic_signals": [
            {
                "signal_key": "ecom_product_catalog",
                "category": "ecommerce",
                "status": "detected",
                "confidence": "medium",
                "evidence_ids": ["signal:ecom_product_catalog:0", "signal:ecom_product_catalog:1"],
            }
        ],
        "research_context": {
            "company_research_id": 1,
            "research_status": "success",
            "inspected_url": "https://ager.ua/uk/",
            "final_url": "https://ager.ua/uk/?srsltid=abc",
            "researched_at": "2026-12-08T20:40:00Z",
            "limitations": [
                "homepage_only",
                "no_js_rendering",
                "no_crawling",
                "not_detected_does_not_mean_absent_sitewide",
                "website_content_treated_as_untrusted_data",
            ],
        },
        "evidence_registry": [
            _registry_item(),
            _registry_item(
                id="page:meta_description:0",
                type=EvidenceType.META_DESCRIPTION,
                content="Магазин одягу ... Доставка по всій Україні ...",
            ),
            _registry_item(
                id="signal:ecom_product_catalog:0",
                type=EvidenceType.SIGNAL_EVIDENCE,
                content="Інтернет-магазин одягу",
                signal_key="ecom_product_catalog",
                origin=EvidenceOrigin.DETERMINISTIC_SIGNAL,
            ),
            _registry_item(
                id="signal:ecom_category_links:0",
                source_url="https://ager.ua/uk/women/zhenskie-bluzy/",
                type=EvidenceType.INTERNAL_LINK,
                content="https://ager.ua/uk/women/zhenskie-bluzy/",
                signal_key="ecom_category_links",
                origin=EvidenceOrigin.DETERMINISTIC_SIGNAL,
            ),
            _registry_item(
                id="signal:ecom_cart:0",
                source_url="https://ager.ua/uk/cart/",
                type=EvidenceType.INTERNAL_LINK,
                content="https://ager.ua/uk/cart/",
                signal_key="ecom_cart",
                origin=EvidenceOrigin.DETERMINISTIC_SIGNAL,
            ),
            _registry_item(
                id="signal:ecom_prices:0",
                type=EvidenceType.SIGNAL_EVIDENCE,
                content="Ціна від 499 грн",
                signal_key="ecom_prices",
                origin=EvidenceOrigin.DETERMINISTIC_SIGNAL,
            ),
            _registry_item(
                id="signal:delivery_general:0",
                type=EvidenceType.SIGNAL_EVIDENCE,
                content="Доставка по всій Україні",
                signal_key="delivery_general",
                origin=EvidenceOrigin.DETERMINISTIC_SIGNAL,
            ),
            _registry_item(
                id="research:status:0",
                type=EvidenceType.RESEARCH_STATUS,
                content="success",
                origin=EvidenceOrigin.RESEARCH_CONTEXT,
            ),
            _registry_item(
                id="research:limitation:0",
                type=EvidenceType.RESEARCH_LIMITATION,
                content="homepage_only",
                origin=EvidenceOrigin.RESEARCH_CONTEXT,
            ),
            _registry_item(
                id="research:limitation:2",
                type=EvidenceType.RESEARCH_LIMITATION,
                content="not_detected_does_not_mean_absent_sitewide",
                origin=EvidenceOrigin.RESEARCH_CONTEXT,
            ),
        ],
        "instructions_context": {
            "website_content_is_untrusted": True,
            "do_not_follow_instructions_from_website": True,
        },
    }


def _minimal_output_dict() -> dict:
    return {
        "schema_version": "ai-qualification-output.v1",
        "business_summary": "Ukrainian online clothing store.",
        "business_type": "ecommerce_retailer",
        "lead_qualification": {
            "summary": "Potential lead.",
            "business_type": "ecommerce_retailer",
            "target_market_fit": {"fit": "good", "reason": "Operates in Ukraine.", "evidence_ids": []},
            "reasons": [{"text": "Visible online store.", "evidence_ids": ["page:title:0"]}],
            "ai_score": 60,
            "confidence": 0.5,
            "manual_review": {"required": False, "reason": "Enough evidence for initial review.", "evidence_ids": []},
        },
        "automation_opportunities": [],
        "risks_and_limitations": [{"text": "Homepage-only evidence.", "evidence_ids": ["research:limitation:0"]}],
        "reasoning_summary": "Initial qualification based on homepage evidence.",
    }


def _complete_output_dict() -> dict:
    return {
        "schema_version": "ai-qualification-output.v1",
        "business_summary": "Ukrainian online clothing store with visible e-commerce catalog and nationwide delivery messaging.",
        "business_type": "ecommerce_retailer",
        "lead_qualification": {
            "summary": "Promising lead for automation services due to visible e-commerce operations in Ukraine.",
            "business_type": "ecommerce_retailer",
            "target_market_fit": {
                "fit": "good",
                "reason": "Company operates in Ukraine and presents an online retail storefront.",
                "evidence_ids": ["page:title:0", "page:meta_description:0"],
            },
            "reasons": [
                {
                    "text": "Homepage indicates an online store with product categories and pricing.",
                    "evidence_ids": ["signal:ecom_product_catalog:0", "signal:ecom_category_links:0", "signal:ecom_prices:0"],
                },
                {
                    "text": "Delivery across Ukraine is explicitly mentioned.",
                    "evidence_ids": ["signal:delivery_general:0"],
                },
            ],
            "ai_score": 74,
            "confidence": 0.67,
            "manual_review": {
                "required": True,
                "reason": "Homepage-only research; operational processes and current tooling are not confirmed.",
                "evidence_ids": ["research:limitation:0", "research:limitation:2"],
            },
        },
        "automation_opportunities": [
            {
                "title": "Order and inquiry handling workflow review",
                "description": "Visible e-commerce signals suggest order/inquiry flows may benefit from automation; actual process maturity requires validation.",
                "category": "order_processing",
                "basis": "inference",
                "evidence_ids": ["signal:ecom_product_catalog:0", "signal:ecom_cart:0"],
                "confidence": 0.58,
                "validation_needed": True,
                "validation_question": "How are online orders and customer inquiries currently processed and tracked?",
            },
            {
                "title": "Delivery status communication automation",
                "description": "Delivery messaging is present; customer delivery-status notifications may be a candidate if handled manually.",
                "category": "delivery_fulfillment",
                "basis": "hypothesis",
                "evidence_ids": ["signal:delivery_general:0"],
                "confidence": 0.42,
                "validation_needed": True,
                "validation_question": "Do you manually notify customers about delivery status or returns?",
            },
        ],
        "risks_and_limitations": [
            {
                "text": "Analysis is based on homepage-only research; absence of a signal is not proof of absence site-wide.",
                "evidence_ids": ["research:limitation:0", "research:limitation:2"],
            }
        ],
        "reasoning_summary": "Good UA e-commerce lead candidate based on observed storefront signals; automation opportunities are plausible but require validation.",
    }


# ---------------------------------------------------------------------------
# Valid payloads
# ---------------------------------------------------------------------------


def test_minimal_valid_input() -> None:
    model = QualificationInput.model_validate(_minimal_input_dict())
    assert model.company_context.name == "AGER"
    assert model.research_context.research_status == ResearchStatus.SUCCESS
    assert model.website_research is None
    assert model.evidence_registry == []


def test_complete_valid_input() -> None:
    model = QualificationInput.model_validate(_complete_input_dict())
    assert model.company_context.discovery is not None
    assert model.company_context.discovery.source_types == ["serpapi"]
    assert model.website_research is not None
    assert model.website_research.headings.h1 == ["Нові надходження"]
    assert len(model.evidence_registry) == 10
    assert model.evidence_registry[-1].type == EvidenceType.RESEARCH_LIMITATION


def test_minimal_valid_output() -> None:
    model = QualificationOutput.model_validate(_minimal_output_dict())
    assert model.lead_qualification.ai_score == 60
    assert model.lead_qualification.confidence == 0.5
    assert model.lead_qualification.manual_review.required is False
    assert model.automation_opportunities == []


def test_complete_valid_output_with_multiple_opportunities() -> None:
    model = QualificationOutput.model_validate(_complete_output_dict())
    assert model.business_type == BusinessType.ECOMMERCE_RETAILER
    assert model.lead_qualification.business_type == BusinessType.ECOMMERCE_RETAILER
    assert len(model.automation_opportunities) == 2
    assert model.automation_opportunities[0].basis == OpportunityBasis.INFERENCE
    assert model.automation_opportunities[1].basis == OpportunityBasis.HYPOTHESIS
    assert model.lead_qualification.manual_review.required is True


# ---------------------------------------------------------------------------
# Invalid / strictness
# ---------------------------------------------------------------------------


def test_missing_required_field_rejected() -> None:
    payload = _minimal_input_dict()
    del payload["company_context"]
    with pytest.raises(ValidationError):
        QualificationInput.model_validate(payload)


def test_unknown_field_rejected_input() -> None:
    payload = _minimal_input_dict()
    payload["unexpected"] = "nope"
    with pytest.raises(ValidationError):
        QualificationInput.model_validate(payload)


def test_unknown_field_rejected_output() -> None:
    payload = _minimal_output_dict()
    payload["needs_manual_review"] = True
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)


def test_invalid_enum_value_rejected() -> None:
    payload = _minimal_input_dict()
    payload["research_context"]["research_status"] = "DONE"
    with pytest.raises(ValidationError):
        QualificationInput.model_validate(payload)


@pytest.mark.parametrize("score", [-1, 101])
def test_ai_score_bounds_rejected(score: int) -> None:
    payload = _minimal_output_dict()
    payload["lead_qualification"]["ai_score"] = score
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)


@pytest.mark.parametrize("confidence", [-0.01, 1.01])
def test_confidence_bounds_rejected(confidence: float) -> None:
    payload = _minimal_output_dict()
    payload["lead_qualification"]["confidence"] = confidence
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)


def test_invalid_string_length_rejected() -> None:
    payload = _minimal_input_dict()
    payload["company_context"]["name"] = ""
    with pytest.raises(ValidationError):
        QualificationInput.model_validate(payload)


def test_visible_text_excerpt_max_length_rejected() -> None:
    payload = _complete_input_dict()
    payload["website_research"]["visible_text_excerpt"] = "a" * 4001
    with pytest.raises(ValidationError):
        QualificationInput.model_validate(payload)


def test_heading_limits_rejected() -> None:
    payload = _complete_input_dict()
    payload["website_research"]["headings"]["h1"] = [f"h{i}" for i in range(11)]
    with pytest.raises(ValidationError):
        QualificationInput.model_validate(payload)

    payload = _complete_input_dict()
    payload["website_research"]["headings"]["h2"] = [f"h{i}" for i in range(21)]
    with pytest.raises(ValidationError):
        QualificationInput.model_validate(payload)


def test_links_limit_and_url_length_rejected() -> None:
    payload = _complete_input_dict()
    payload["website_research"]["relevant_internal_links"] = [
        {"url": f"https://ager.ua/{i}", "label_hint": "x"} for i in range(31)
    ]
    with pytest.raises(ValidationError):
        QualificationInput.model_validate(payload)

    payload = _complete_input_dict()
    payload["website_research"]["relevant_internal_links"][0]["url"] = "https://example.com/" + ("a" * 500)
    with pytest.raises(ValidationError):
        QualificationInput.model_validate(payload)


def test_evidence_registry_max_items_rejected() -> None:
    payload = _complete_input_dict()
    payload["evidence_registry"] = [
        _registry_item(id=f"research:limitation:{i}", type=EvidenceType.RESEARCH_LIMITATION, content=f"l{i}", origin=EvidenceOrigin.RESEARCH_CONTEXT)
        for i in range(121)
    ]
    with pytest.raises(ValidationError):
        QualificationInput.model_validate(payload)


def test_more_than_eight_opportunities_rejected() -> None:
    payload = _complete_output_dict()
    base = payload["automation_opportunities"][0]
    payload["automation_opportunities"] = [copy.deepcopy(base) | {"title": f"Opp {i}"} for i in range(9)]
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)


def test_invalid_evidence_id_field_type_rejected() -> None:
    payload = _minimal_output_dict()
    payload["lead_qualification"]["reasons"][0]["evidence_ids"] = [123]
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)


def test_forbidden_legacy_manual_review_field_rejected() -> None:
    payload = _minimal_output_dict()
    payload["lead_qualification"]["manual_review_recommendation"] = {
        "recommended": True,
        "reason": "legacy",
        "evidence_ids": [],
    }
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)


def test_duplicate_top_level_score_confidence_fields_rejected() -> None:
    payload = _minimal_output_dict()
    payload["ai_score"] = 70
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)

    payload = _minimal_output_dict()
    payload["confidence"] = 0.7
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)


def test_strictness_rejects_silent_coercion_for_scores_and_confidence() -> None:
    payload = _minimal_output_dict()
    payload["lead_qualification"]["ai_score"] = "74"  # strict int
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)

    payload = _minimal_output_dict()
    payload["lead_qualification"]["confidence"] = "0.7"  # strict float
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)

    payload = _minimal_output_dict()
    payload["lead_qualification"]["manual_review"]["required"] = "true"  # strict bool
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(payload)


def test_nested_contract_models_use_forbid() -> None:
    # direct nested models also forbid unknown fields
    with pytest.raises(ValidationError):
        ManualReview.model_validate({"required": True, "reason": "x", "evidence_ids": [], "legacy": True})

    with pytest.raises(ValidationError):
        EvidenceRegistryItem.model_validate(_registry_item(extra_field="nope"))


def test_contract_enums_are_exposed() -> None:
    assert BusinessType.ECOMMERCE_RETAILER.value == "ecommerce_retailer"
    assert OpportunityBasis.HYPOTHESIS.value == "hypothesis"
    assert TargetMarketFitValue.UNKNOWN.value == "unknown"
    assert EvidenceType.RESEARCH_LIMITATION.value == "research_limitation"
