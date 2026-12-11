"""Semantic validation for AI qualification output.

Deterministic, pure validation only (no DB/HTTP/LLM).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from integrations.qualification.evidence import resolve_evidence_ids, validate_evidence_registry
from integrations.qualification.exceptions import (
    EvidenceRegistryError,
    QualificationInputError,
    QualificationOutputError,
    QualificationSemanticError,
)
from integrations.qualification.schemas import (
    AutomationOpportunity,
    EvidenceRegistryItem,
    QualificationInput,
    QualificationOutput,
    ResearchStatus,
)


_RESEARCH_NOT_SUCCESS_REASONS: dict[ResearchStatus, str] = {
    ResearchStatus.FAILED: "research_status_failed",
    ResearchStatus.BLOCKED: "research_status_blocked",
    ResearchStatus.UNSUPPORTED: "research_status_unsupported",
}


@dataclass(frozen=True, slots=True)
class SemanticValidationResult:
    """Result of deterministic semantic validation."""

    output: QualificationOutput
    manual_review_required: bool
    manual_review_reasons: tuple[str, ...]
    resolved_evidence: dict[str, EvidenceRegistryItem]
    warnings: tuple[str, ...] = field(default_factory=tuple)


def _parse_input(value: QualificationInput | dict[str, Any]) -> QualificationInput:
    if isinstance(value, QualificationInput):
        return value
    if not isinstance(value, dict):
        raise QualificationInputError("Qualification input must be a QualificationInput or dict.")
    try:
        return QualificationInput.model_validate(value)
    except ValidationError as exc:
        raise QualificationInputError(f"Invalid qualification input: {exc}") from exc


def _parse_output(value: QualificationOutput | dict[str, Any]) -> QualificationOutput:
    if isinstance(value, QualificationOutput):
        return value
    if not isinstance(value, dict):
        raise QualificationOutputError("Qualification output must be a QualificationOutput or dict.")
    try:
        return QualificationOutput.model_validate(value)
    except ValidationError as exc:
        raise QualificationOutputError(f"Invalid qualification output: {exc}") from exc


def collect_output_evidence_ids(output: QualificationOutput) -> list[str]:
    """Collect evidence IDs from all output sections in deterministic order."""
    ids: list[str] = []
    ids.extend(output.lead_qualification.target_market_fit.evidence_ids)
    for reason in output.lead_qualification.reasons:
        ids.extend(reason.evidence_ids)
    ids.extend(output.lead_qualification.manual_review.evidence_ids)
    for opportunity in output.automation_opportunities:
        ids.extend(opportunity.evidence_ids)
    for risk in output.risks_and_limitations:
        ids.extend(risk.evidence_ids)
    return ids


def _dedupe_ids_preserve_order(ids: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in ids:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _normalize_output_evidence_ids(output: QualificationOutput) -> QualificationOutput:
    """Return a copy with duplicate IDs removed per evidence_ids array (order preserved)."""
    normalized_reasons = [
        reason.model_copy(update={"evidence_ids": _dedupe_ids_preserve_order(reason.evidence_ids)})
        for reason in output.lead_qualification.reasons
    ]
    normalized_opportunities = [
        opportunity.model_copy(update={"evidence_ids": _dedupe_ids_preserve_order(opportunity.evidence_ids)})
        for opportunity in output.automation_opportunities
    ]
    normalized_risks = [
        risk.model_copy(update={"evidence_ids": _dedupe_ids_preserve_order(risk.evidence_ids)})
        for risk in output.risks_and_limitations
    ]

    normalized_lead_qualification = output.lead_qualification.model_copy(
        update={
            "target_market_fit": output.lead_qualification.target_market_fit.model_copy(
                update={
                    "evidence_ids": _dedupe_ids_preserve_order(
                        output.lead_qualification.target_market_fit.evidence_ids
                    )
                }
            ),
            "reasons": normalized_reasons,
            "manual_review": output.lead_qualification.manual_review.model_copy(
                update={
                    "evidence_ids": _dedupe_ids_preserve_order(
                        output.lead_qualification.manual_review.evidence_ids
                    )
                }
            ),
        }
    )

    return output.model_copy(
        update={
            "lead_qualification": normalized_lead_qualification,
            "automation_opportunities": normalized_opportunities,
            "risks_and_limitations": normalized_risks,
        }
    )


def validate_evidence_references(
    output: QualificationOutput,
    registry: list[EvidenceRegistryItem] | list[dict[str, Any]],
) -> tuple[QualificationOutput, dict[str, EvidenceRegistryItem]]:
    """Validate output evidence references and return normalized output + resolved map.

    Rules:
    - Validate registry integrity.
    - Validate every referenced ID exists in the supplied registry.
    - Unknown IDs raise EvidenceRegistryError.
    - Duplicate IDs within an individual array are deduped only after all IDs are valid.
    - Original order is preserved.
    """
    validated_registry = validate_evidence_registry(registry)
    all_ids = collect_output_evidence_ids(output)

    # Validate existence of every referenced ID (including duplicates). Unknown IDs fail.
    resolved_items = resolve_evidence_ids(all_ids, validated_registry)

    resolved_evidence: dict[str, EvidenceRegistryItem] = {}
    for item in resolved_items:
        if item.id not in resolved_evidence:
            resolved_evidence[item.id] = item

    normalized_output = _normalize_output_evidence_ids(output)
    return normalized_output, resolved_evidence


def validate_opportunity_semantics(opportunity: AutomationOpportunity, *, index: int) -> list[str]:
    """Validate cross-field opportunity semantics. Returns non-fatal warnings."""
    warnings: list[str] = []
    question = opportunity.validation_question
    has_question = question is not None and bool(question.strip())

    if opportunity.basis.value == "hypothesis":
        if opportunity.validation_needed is not True:
            raise QualificationSemanticError(
                f"automation_opportunities[{index}]: hypothesis requires validation_needed=true."
            )
        if not has_question:
            raise QualificationSemanticError(
                f"automation_opportunities[{index}]: hypothesis requires a non-empty validation_question."
            )

    if opportunity.validation_needed is False and question is not None:
        raise QualificationSemanticError(
            f"automation_opportunities[{index}]: validation_question must be null when validation_needed is false."
        )

    if opportunity.validation_needed is True and not has_question:
        raise QualificationSemanticError(
            f"automation_opportunities[{index}]: validation_question is required when validation_needed is true."
        )

    if opportunity.basis.value == "inference" and opportunity.validation_needed is not True:
        warnings.append(f"opportunity[{index}]:inference_without_validation")

    # Grounding warnings (non-fatal): text presupposing an existing system that
    # channel/program evidence cannot establish, and single-evidence "observed"
    # claims whose support is necessarily thin.
    _presupposed = re.search(
        r"existing\s+(telegram\s+)?(bot|cabinet|portal|integration|system)"
        r"|expand\w*\s+(the\s+)?(existing\s+)?(telegram\s+)?bot"
        r"|існуюч\w*\s+(бот|телеграм[- ]?бот)"
        r"|розширення\s+функцій[^.]{0,40}бот"
        r"|partner\s+cabinet|кабінет\s+партнер",
        f"{opportunity.title} {opportunity.description}",
        flags=re.IGNORECASE,
    )
    if _presupposed:
        warnings.append(f"opportunity[{index}]:presupposed_existing_system")
    if opportunity.basis.value == "observed" and len(opportunity.evidence_ids) == 1:
        warnings.append(f"opportunity[{index}]:single_evidence_observed")

    return warnings


def validate_lead_qualification_semantics(
    output: QualificationOutput,
    qualification_input: QualificationInput,
) -> tuple[bool, list[str], list[str]]:
    """Validate lead-qualification semantics and compute effective manual-review policy.

    Returns:
        (manual_review_required, manual_review_reasons, warnings)
    """
    if output.business_type != output.lead_qualification.business_type:
        raise QualificationSemanticError(
            "business_type mismatch: top-level business_type must match lead_qualification.business_type."
        )

    manual_review_required = bool(output.lead_qualification.manual_review.required)
    reasons: list[str] = []
    warnings: list[str] = []

    if manual_review_required:
        reasons.append("model_manual_review_required")

    research_status = qualification_input.research_context.research_status
    status_reason = _RESEARCH_NOT_SUCCESS_REASONS.get(research_status)
    if status_reason is not None:
        manual_review_required = True
        reasons.append(status_reason)
        warnings.append(f"research_status:{research_status.value}")

    # Preserve deterministic, unique reason codes.
    deduped_reasons: list[str] = []
    seen: set[str] = set()
    for reason in reasons:
        if reason in seen:
            continue
        seen.add(reason)
        deduped_reasons.append(reason)

    deduped_warnings: list[str] = []
    seen_warnings: set[str] = set()
    for warning in warnings:
        if warning in seen_warnings:
            continue
        seen_warnings.add(warning)
        deduped_warnings.append(warning)

    return manual_review_required, deduped_reasons, deduped_warnings


def validate_qualification_output(
    output: QualificationOutput | dict[str, Any],
    qualification_input: QualificationInput | dict[str, Any],
    registry: list[EvidenceRegistryItem] | list[dict[str, Any]] | None = None,
) -> SemanticValidationResult:
    """Validate LLM qualification output against contract semantics and evidence registry.

    Args:
        output: QualificationOutput model or dict.
        qualification_input: QualificationInput model or dict.
        registry: Evidence registry items. Defaults to qualification_input.evidence_registry.

    Returns:
        SemanticValidationResult with normalized output and effective manual-review policy.

    Raises:
        QualificationInputError: invalid qualification input.
        QualificationOutputError: invalid qualification output schema.
        EvidenceRegistryError: malformed registry or unknown evidence references.
        QualificationSemanticError: semantic contract violation.
    """
    parsed_input = _parse_input(qualification_input)
    parsed_output = _parse_output(output)

    effective_registry = parsed_input.evidence_registry if registry is None else registry
    # validate_evidence_references validates registry integrity and reference existence.
    normalized_output, resolved_evidence = validate_evidence_references(parsed_output, effective_registry)

    warnings: list[str] = []
    for index, opportunity in enumerate(normalized_output.automation_opportunities):
        warnings.extend(validate_opportunity_semantics(opportunity, index=index))

    manual_review_required, manual_review_reasons, policy_warnings = validate_lead_qualification_semantics(
        normalized_output,
        parsed_input,
    )
    warnings.extend(policy_warnings)

    # Deterministic unique warnings.
    deduped_warnings: list[str] = []
    seen: set[str] = set()
    for warning in warnings:
        if warning in seen:
            continue
        seen.add(warning)
        deduped_warnings.append(warning)

    return SemanticValidationResult(
        output=normalized_output,
        manual_review_required=manual_review_required,
        manual_review_reasons=tuple(manual_review_reasons),
        resolved_evidence=resolved_evidence,
        warnings=tuple(deduped_warnings),
    )
