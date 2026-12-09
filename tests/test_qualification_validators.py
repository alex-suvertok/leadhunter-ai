"""Tests for deterministic semantic validation (Phase 5.1.5.2)."""

from __future__ import annotations

import copy

import pytest

from integrations.qualification.exceptions import (
    EvidenceRegistryError,
    QualificationInputError,
    QualificationOutputError,
    QualificationSemanticError,
)
from integrations.qualification.schemas import QualificationOutput
from integrations.qualification.validators import (
    collect_output_evidence_ids,
    validate_evidence_references,
    validate_qualification_output,
)


def _registry() -> list[dict]:
    return [
        {"id": "page:title:0", "source_url": "https://ager.ua/uk/", "type": "page_title", "content": "Інтернет-магазин одягу AGER", "origin": "page_field"},
        {"id": "page:meta_description:0", "source_url": "https://ager.ua/uk/", "type": "meta_description", "content": "Доставка по всій Україні", "origin": "page_field"},
        {"id": "page:h1:0", "source_url": "https://ager.ua/uk/", "type": "heading", "content": "Нові надходження", "origin": "page_field"},
        {"id": "signal:ecom_product_catalog:0", "source_url": "https://ager.ua/uk/", "type": "signal_evidence", "content": "Інтернет-магазин одягу", "signal_key": "ecom_product_catalog", "origin": "deterministic_signal"},
        {"id": "signal:delivery_general:0", "source_url": "https://ager.ua/uk/", "type": "signal_evidence", "content": "Доставка по всій Україні", "signal_key": "delivery_general", "origin": "deterministic_signal"},
        {"id": "research:status:0", "source_url": "https://ager.ua/uk/", "type": "research_status", "content": "success", "origin": "research_context"},
        {"id": "research:limitation:0", "source_url": "https://ager.ua/uk/", "type": "research_limitation", "content": "homepage_only", "origin": "research_context"},
    ]


def _input(*, research_status: str = "success", business_type: str = "ecommerce_retailer") -> dict:
    return {
        "schema_version": "ai-qualification-input.v1",
        "analysis_type": "lead_qualification_v1",
        "company_context": {"name": "AGER", "domain": "ager.ua", "website": "https://ager.ua", "country": "UA"},
        "research_context": {"research_status": research_status, "limitations": ["homepage_only"], "final_url": "https://ager.ua/uk/"},
        "deterministic_signals": [],
        "evidence_registry": _registry(),
    }


def _opportunity(*, basis: str = "observed", validation_needed: bool = False, validation_question: str | None = None) -> dict:
    return {
        "title": "Order intake automation",
        "description": "Observed catalog and delivery signals suggest order handling workflow.",
        "category": "order_processing",
        "basis": basis,
        "evidence_ids": ["signal:ecom_product_catalog:0"],
        "confidence": 0.7,
        "validation_needed": validation_needed,
        "validation_question": validation_question,
    }


def _output(
    *,
    business_type: str = "ecommerce_retailer",
    lead_business_type: str | None = None,
    opportunities: list[dict] | None = None,
    manual_review_required: bool = False,
    manual_review_evidence_ids: list[str] | None = None,
    target_market_fit_ids: list[str] | None = None,
    reason_ids: list[str] | None = None,
    risk_ids: list[str] | None = None,
    ai_score: int = 74,
    confidence: float = 0.67,
) -> dict:
    return {
        "schema_version": "ai-qualification-output.v1",
        "business_summary": "AGER appears to be an ecommerce retailer based on visible homepage evidence.",
        "business_type": business_type,
        "lead_qualification": {
            "summary": "Relevant ecommerce lead with visible catalog and delivery signals.",
            "business_type": lead_business_type or business_type,
            "target_market_fit": {
                "fit": "good",
                "reason": "Ukrainian ecommerce business with visible product/catalog signals.",
                "evidence_ids": ["page:title:0"] if target_market_fit_ids is None else target_market_fit_ids,
            },
            "reasons": [
                {"text": "Visible ecommerce/catalog evidence.", "evidence_ids": ["signal:ecom_product_catalog:0"] if reason_ids is None else reason_ids},
            ],
            "ai_score": ai_score,
            "confidence": confidence,
            "manual_review": {
                "required": manual_review_required,
                "reason": "Review before outreach." if manual_review_required else "Sufficient homepage evidence for initial qualification.",
                "evidence_ids": ["research:limitation:0"] if manual_review_evidence_ids is None else manual_review_evidence_ids,
            },
        },
        "automation_opportunities": opportunities if opportunities is not None else [_opportunity()],
        "risks_and_limitations": [
            {"text": "Homepage-only evidence.", "evidence_ids": ["research:limitation:0"] if risk_ids is None else risk_ids}
        ],
        "reasoning_summary": "Conclusion is based on visible homepage and deterministic signal evidence only.",
    }


# ---------------------------------------------------------------------------
# Opportunity semantics
# ---------------------------------------------------------------------------


def test_valid_observed_opportunity() -> None:
    result = validate_qualification_output(_output(opportunities=[_opportunity(basis="observed")]), _input(), _registry())
    assert result.output.automation_opportunities[0].basis.value == "observed"
    assert result.manual_review_required is False


def test_valid_inference_opportunity() -> None:
    result = validate_qualification_output(
        _output(opportunities=[_opportunity(basis="inference", validation_needed=True, validation_question="Confirm order workflow?")]),
        _input(),
        _registry(),
    )
    assert result.output.automation_opportunities[0].basis.value == "inference"


def test_valid_hypothesis_with_validation_question() -> None:
    result = validate_qualification_output(
        _output(opportunities=[_opportunity(basis="hypothesis", validation_needed=True, validation_question="Is order handling manual?")]),
        _input(),
        _registry(),
    )
    assert result.output.automation_opportunities[0].basis.value == "hypothesis"


def test_hypothesis_without_validation_needed_rejected() -> None:
    with pytest.raises(QualificationSemanticError, match="hypothesis requires validation_needed=true"):
        validate_qualification_output(
            _output(opportunities=[_opportunity(basis="hypothesis", validation_needed=False, validation_question="Q?")]),
            _input(),
            _registry(),
        )


def test_hypothesis_with_null_question_rejected() -> None:
    with pytest.raises(QualificationSemanticError, match="requires a non-empty validation_question"):
        validate_qualification_output(
            _output(opportunities=[_opportunity(basis="hypothesis", validation_needed=True, validation_question=None)]),
            _input(),
            _registry(),
        )


def test_validation_needed_false_with_question_rejected() -> None:
    with pytest.raises(QualificationSemanticError, match="validation_question must be null"):
        validate_qualification_output(
            _output(opportunities=[_opportunity(basis="observed", validation_needed=False, validation_question="Should be null")]),
            _input(),
            _registry(),
        )


def test_inference_without_validation_accepted_with_warning() -> None:
    result = validate_qualification_output(
        _output(opportunities=[_opportunity(basis="inference", validation_needed=False, validation_question=None)]),
        _input(),
        _registry(),
    )
    assert result.output.automation_opportunities[0].basis.value == "inference"
    assert "opportunity[0]:inference_without_validation" in result.warnings


# ---------------------------------------------------------------------------
# Evidence references
# ---------------------------------------------------------------------------


def test_valid_ids_across_all_sections() -> None:
    output = _output(
        target_market_fit_ids=["page:title:0"],
        reason_ids=["signal:ecom_product_catalog:0", "page:meta_description:0"],
        manual_review_evidence_ids=["research:status:0"],
        opportunities=[{
            **_opportunity(),
            "evidence_ids": ["signal:ecom_product_catalog:0", "page:h1:0"],
        }],
        risk_ids=["research:limitation:0", "research:status:0"],
    )
    result = validate_qualification_output(output, _input(), _registry())
    assert "page:title:0" in result.resolved_evidence
    assert "research:limitation:0" in result.resolved_evidence


@pytest.mark.parametrize(
    ("field_path", "bad_output"),
    [
        ("target_market_fit", _output(target_market_fit_ids=["missing:0"])),
        ("reasons", _output(reason_ids=["missing:0"])),
        ("manual_review", _output(manual_review_evidence_ids=["missing:0"])),
        ("opportunities", _output(opportunities=[{**_opportunity(), "evidence_ids": ["missing:0"]}])),
        ("risks", _output(risk_ids=["missing:0"])),
    ],
)
def test_unknown_id_rejected_in_each_section(field_path: str, bad_output: dict) -> None:
    with pytest.raises(EvidenceRegistryError, match="Unknown evidence ID"):
        validate_qualification_output(bad_output, _input(), _registry())
    assert field_path  # parametrization label used


def test_duplicate_valid_ids_deduped_per_array_preserving_order() -> None:
    original = _output(
        reason_ids=["signal:ecom_product_catalog:0", "page:title:0", "signal:ecom_product_catalog:0", "page:title:0"],
        manual_review_evidence_ids=["research:limitation:0", "research:limitation:0"],
    )
    original_copy = copy.deepcopy(original)

    result = validate_qualification_output(original, _input(), _registry())

    assert result.output.lead_qualification.reasons[0].evidence_ids == [
        "signal:ecom_product_catalog:0",
        "page:title:0",
    ]
    assert result.output.lead_qualification.manual_review.evidence_ids == ["research:limitation:0"]
    # original dict untouched
    assert original == original_copy
    # original pydantic model instance would also be untouched; verify by parsing original separately
    parsed_original = QualificationOutput.model_validate(original_copy)
    assert parsed_original.lead_qualification.reasons[0].evidence_ids == [
        "signal:ecom_product_catalog:0",
        "page:title:0",
        "signal:ecom_product_catalog:0",
        "page:title:0",
    ]


def test_duplicate_ids_where_one_unknown_rejected() -> None:
    output = _output(reason_ids=["signal:ecom_product_catalog:0", "missing:0", "signal:ecom_product_catalog:0"])
    with pytest.raises(EvidenceRegistryError, match="Unknown evidence ID: 'missing:0'"):
        validate_qualification_output(output, _input(), _registry())


def test_original_output_model_not_mutated() -> None:
    original = QualificationOutput.model_validate(
        _output(reason_ids=["signal:ecom_product_catalog:0", "signal:ecom_product_catalog:0"])
    )
    before = original.model_dump(mode="json")

    result = validate_qualification_output(original, _input(), _registry())

    assert original.model_dump(mode="json") == before
    assert result.output is not original
    assert result.output.lead_qualification.reasons[0].evidence_ids == ["signal:ecom_product_catalog:0"]


def test_resolved_evidence_preserves_registry_provenance() -> None:
    result = validate_qualification_output(_output(), _input(), _registry())
    item = result.resolved_evidence["signal:ecom_product_catalog:0"]
    assert item.id == "signal:ecom_product_catalog:0"
    assert item.source_url == "https://ager.ua/uk/"
    assert item.signal_key == "ecom_product_catalog"
    assert item.origin.value == "deterministic_signal"
    assert item.type.value == "signal_evidence"
    assert item.content == "Інтернет-магазин одягу"


# ---------------------------------------------------------------------------
# Lead qualification semantics / effective manual review
# ---------------------------------------------------------------------------


def test_matching_business_types_accepted() -> None:
    result = validate_qualification_output(_output(business_type="ecommerce_retailer"), _input(), _registry())
    assert result.output.business_type.value == "ecommerce_retailer"


def test_mismatching_business_types_rejected() -> None:
    with pytest.raises(QualificationSemanticError, match="business_type mismatch"):
        validate_qualification_output(
            _output(business_type="ecommerce_retailer", lead_business_type="services_company"),
            _input(),
            _registry(),
        )


def test_model_requests_manual_review_effective_true() -> None:
    result = validate_qualification_output(_output(manual_review_required=True), _input(), _registry())
    assert result.manual_review_required is True
    assert "model_manual_review_required" in result.manual_review_reasons
    assert result.output.lead_qualification.manual_review.required is True


@pytest.mark.parametrize(("status", "reason_code"), [
    ("failed", "research_status_failed"),
    ("blocked", "research_status_blocked"),
    ("unsupported", "research_status_unsupported"),
])
def test_non_success_research_forces_effective_manual_review(status: str, reason_code: str) -> None:
    original = _output(manual_review_required=False, ai_score=88, confidence=0.91)
    result = validate_qualification_output(original, _input(research_status=status), _registry())

    assert result.manual_review_required is True
    assert reason_code in result.manual_review_reasons
    # original model decision preserved in normalized copy
    assert result.output.lead_qualification.manual_review.required is False
    # score/confidence unchanged
    assert result.output.lead_qualification.ai_score == 88
    assert result.output.lead_qualification.confidence == 0.91


def test_non_success_research_does_not_automatically_reject_lead() -> None:
    result = validate_qualification_output(_output(ai_score=55), _input(research_status="failed"), _registry())
    assert isinstance(result.output, QualificationOutput)
    assert result.manual_review_required is True


def test_model_manual_review_and_non_success_research_both_recorded() -> None:
    result = validate_qualification_output(_output(manual_review_required=True), _input(research_status="blocked"), _registry())
    assert result.manual_review_required is True
    assert result.manual_review_reasons == ("model_manual_review_required", "research_status_blocked")


# ---------------------------------------------------------------------------
# Other cases
# ---------------------------------------------------------------------------


def test_valid_output_with_zero_opportunities() -> None:
    result = validate_qualification_output(_output(opportunities=[]), _input(), _registry())
    assert result.output.automation_opportunities == []


def test_empty_registry_rejected_when_references_exist() -> None:
    with pytest.raises(EvidenceRegistryError, match="Unknown evidence ID"):
        validate_qualification_output(_output(), _input(), [])


def test_invalid_registry_item_rejected() -> None:
    bad_registry = [{"id": "broken"}]
    with pytest.raises(EvidenceRegistryError, match="Evidence registry item"):
        validate_qualification_output(_output(), _input(), bad_registry)


def test_invalid_output_dict_raises_output_error() -> None:
    with pytest.raises(QualificationOutputError, match="Invalid qualification output"):
        validate_qualification_output({"bad": "payload"}, _input(), _registry())


def test_invalid_input_dict_raises_input_error() -> None:
    with pytest.raises(QualificationInputError, match="Invalid qualification input"):
        validate_qualification_output(_output(), {"bad": "payload"}, _registry())


def test_confidence_and_score_boundaries_accepted() -> None:
    low = validate_qualification_output(_output(ai_score=0, confidence=0.0), _input(), _registry())
    high = validate_qualification_output(_output(ai_score=100, confidence=1.0), _input(), _registry())
    assert low.output.lead_qualification.ai_score == 0
    assert low.output.lead_qualification.confidence == 0.0
    assert high.output.lead_qualification.ai_score == 100
    assert high.output.lead_qualification.confidence == 1.0


def test_collect_output_evidence_ids_deterministic_order() -> None:
    output = QualificationOutput.model_validate(_output())
    ids = collect_output_evidence_ids(output)
    assert ids == [
        "page:title:0",
        "signal:ecom_product_catalog:0",
        "research:limitation:0",
        "signal:ecom_product_catalog:0",
        "research:limitation:0",
    ]


def test_validate_evidence_references_returns_normalized_copy_and_map() -> None:
    output = QualificationOutput.model_validate(_output(reason_ids=["page:title:0", "page:title:0"]))
    normalized, resolved = validate_evidence_references(output, _registry())
    assert normalized.lead_qualification.reasons[0].evidence_ids == ["page:title:0"]
    assert output.lead_qualification.reasons[0].evidence_ids == ["page:title:0", "page:title:0"]
    assert resolved["page:title:0"].content == "Інтернет-магазин одягу AGER"
