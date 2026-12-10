"""Controlled orchestration for lead qualification + persistence (Phase 5.4.3).

Composes existing qualification and persistence services without duplicating
their business logic.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any

from apps.companies.models import CompanyResearch
from apps.leads.models import Lead
from integrations.qualification.exceptions import (
    EvidenceRegistryError,
    QualificationInputError,
    QualificationOutputError,
    QualificationPersistenceError,
    QualificationProviderAuthError,
    QualificationProviderConfigError,
    QualificationProviderError,
    QualificationProviderNetworkError,
    QualificationProviderQuotaError,
    QualificationProviderResponseError,
    QualificationProviderTimeoutError,
    QualificationSemanticError,
    QualificationValidationError,
)
from integrations.qualification.eligibility import evaluate_qualification_eligibility
from integrations.qualification.persistence import persist_qualification_analysis
from integrations.qualification.service import (
    QualificationAnalysisPayload,
    run_gemini_qualification,
)

logger = logging.getLogger(__name__)


class QualificationPipelineStatus:
    COMPLETED = "completed"
    INELIGIBLE = "ineligible"
    FAILED = "failed"


class QualificationFailureCategory:
    INVALID_INPUT = "invalid_input"
    IDENTITY_MISMATCH = "identity_mismatch"
    INELIGIBLE_RESEARCH_STATUS = "ineligible_research_status"
    INSUFFICIENT_RESEARCH_DATA = "insufficient_research_data"
    PROVIDER_CONFIG = "provider_config"
    PROVIDER_AUTH = "provider_auth"
    PROVIDER_QUOTA = "provider_quota"
    PROVIDER_TIMEOUT = "provider_timeout"
    PROVIDER_NETWORK = "provider_network"
    PROVIDER_RESPONSE = "provider_response"
    QUALIFICATION_INPUT = "qualification_input"
    OUTPUT_VALIDATION = "output_validation"
    SEMANTIC_VALIDATION = "semantic_validation"
    EVIDENCE_VALIDATION = "evidence_validation"
    DETERMINISTIC_SCORING = "deterministic_scoring"
    PERSISTENCE = "persistence"
    UNEXPECTED = "unexpected"


@dataclass(frozen=True, slots=True)
class QualificationPipelineResult:
    """Unified orchestration result for qualification pipeline execution."""

    status: str
    lead_id: int | None
    company_id: int | None
    company_research_id: int | None
    analysis_id: int | None
    ai_score: int | None
    deterministic_score: int | None
    final_score: int | None
    manual_review_required: bool | None
    manual_review_reasons: tuple[str, ...]
    warnings: tuple[str, ...]
    provider: str | None
    model: str | None
    prompt_version: str | None
    duration_ms: int | None
    failure_category: str | None
    error_message: str | None


def _safe_error_message(exc: Exception) -> str:
    # Never expose secrets/raw payloads. Keep message short and non-sensitive.
    msg = " ".join((str(exc) or exc.__class__.__name__).split())
    return msg[:300]


def _duration_ms(start: float) -> int:
    return int(round((time.monotonic() - start) * 1000))


def _result(
    *,
    status: str,
    lead: Lead | None,
    company_research: CompanyResearch | None,
    analysis_id: int | None = None,
    ai_score: int | None = None,
    deterministic_score: int | None = None,
    final_score: int | None = None,
    manual_review_required: bool | None = None,
    manual_review_reasons: tuple[str, ...] | list[str] = (),
    warnings: tuple[str, ...] | list[str] = (),
    provider: str | None = None,
    model: str | None = None,
    prompt_version: str | None = None,
    duration_ms: int | None = None,
    failure_category: str | None = None,
    error_message: str | None = None,
) -> QualificationPipelineResult:
    return QualificationPipelineResult(
        status=status,
        lead_id=getattr(lead, "id", None),
        company_id=getattr(lead, "company_id", None) or getattr(company_research, "company_id", None),
        company_research_id=getattr(company_research, "id", None),
        analysis_id=analysis_id,
        ai_score=ai_score,
        deterministic_score=deterministic_score,
        final_score=final_score,
        manual_review_required=manual_review_required,
        manual_review_reasons=tuple(manual_review_reasons),
        warnings=tuple(warnings),
        provider=provider,
        model=model,
        prompt_version=prompt_version,
        duration_ms=duration_ms,
        failure_category=failure_category,
        error_message=error_message,
    )


def _log(event: str, *, execution_id: str, stage: str, outcome: str, **fields: Any) -> None:
    # Structured metadata only; no secrets/prompt/response/evidence payloads.
    payload = {
        "event": event,
        "execution_id": execution_id,
        "stage": stage,
        "outcome": outcome,
        **fields,
    }
    if outcome in {"completed"}:
        logger.info("qualification_pipeline", extra={"qualification_pipeline": payload})
    elif outcome in {"ineligible"}:
        logger.warning("qualification_pipeline", extra={"qualification_pipeline": payload})
    else:
        logger.error("qualification_pipeline", extra={"qualification_pipeline": payload})


def _classify_exception(exc: Exception, *, stage: str) -> tuple[str, str]:
    """Return (failure_category, safe_message)."""
    if isinstance(exc, QualificationProviderConfigError):
        return QualificationFailureCategory.PROVIDER_CONFIG, _safe_error_message(exc)
    if isinstance(exc, QualificationProviderAuthError):
        return QualificationFailureCategory.PROVIDER_AUTH, _safe_error_message(exc)
    if isinstance(exc, QualificationProviderQuotaError):
        return QualificationFailureCategory.PROVIDER_QUOTA, _safe_error_message(exc)
    if isinstance(exc, QualificationProviderTimeoutError):
        return QualificationFailureCategory.PROVIDER_TIMEOUT, _safe_error_message(exc)
    if isinstance(exc, QualificationProviderNetworkError):
        return QualificationFailureCategory.PROVIDER_NETWORK, _safe_error_message(exc)
    if isinstance(exc, QualificationProviderResponseError):
        return QualificationFailureCategory.PROVIDER_RESPONSE, _safe_error_message(exc)
    if isinstance(exc, QualificationProviderError):
        return QualificationFailureCategory.PROVIDER_RESPONSE, _safe_error_message(exc)

    if isinstance(exc, QualificationOutputError):
        return QualificationFailureCategory.OUTPUT_VALIDATION, _safe_error_message(exc)
    if isinstance(exc, QualificationSemanticError):
        return QualificationFailureCategory.SEMANTIC_VALIDATION, _safe_error_message(exc)
    if isinstance(exc, EvidenceRegistryError):
        return QualificationFailureCategory.EVIDENCE_VALIDATION, _safe_error_message(exc)

    if isinstance(exc, QualificationPersistenceError):
        return QualificationFailureCategory.PERSISTENCE, _safe_error_message(exc)

    if isinstance(exc, QualificationInputError):
        # Scoring raises QualificationInputError for malformed research/signals.
        if stage == "persistence":
            return QualificationFailureCategory.DETERMINISTIC_SCORING, _safe_error_message(exc)
        return QualificationFailureCategory.QUALIFICATION_INPUT, _safe_error_message(exc)

    if isinstance(exc, QualificationValidationError):
        return QualificationFailureCategory.SEMANTIC_VALIDATION, _safe_error_message(exc)

    if isinstance(exc, (TypeError, ValueError)):
        return QualificationFailureCategory.INVALID_INPUT, _safe_error_message(exc)

    return QualificationFailureCategory.UNEXPECTED, _safe_error_message(exc)


def _validate_preflight(*, lead: Any, company_research: Any) -> tuple[Lead, CompanyResearch]:
    if not isinstance(lead, Lead):
        raise TypeError("lead must be a Lead instance.")
    if not isinstance(company_research, CompanyResearch):
        raise TypeError("company_research must be a CompanyResearch instance.")

    if lead.id is None:
        raise ValueError("lead.id must be set.")
    if company_research.id is None:
        raise ValueError("company_research.id must be set.")
    if lead.company_id is None:
        raise ValueError("lead.company_id must be set.")
    if company_research.company_id is None:
        raise ValueError("company_research.company_id must be set.")

    if company_research.company_id != lead.company_id:
        raise ValueError("company_research.company_id does not match lead.company_id.")

    return lead, company_research


def run_qualification_pipeline(
    *,
    lead: Lead,
    company_research: CompanyResearch,
    provider: Any | None = None,
) -> QualificationPipelineResult:
    """Run qualification + persistence as one controlled pipeline.

    MVP behavior:
    - uses the exact Lead/CompanyResearch provided (no latest-research lookup)
    - rejects ineligible/non-success research before calling Gemini
    - calls run_gemini_qualification() exactly once
    - persists only after successful qualification
    - does not add retries/locks/idempotency/AutomationRun integration
    """
    start = time.monotonic()
    execution_id = str(uuid.uuid4())
    stage = "preflight"
    payload: QualificationAnalysisPayload | None = None

    try:
        validated_lead, validated_research = _validate_preflight(lead=lead, company_research=company_research)

        # Revalidate identity immediately before qualification (defense in depth).
        if validated_research.company_id != validated_lead.company_id:
            raise ValueError("company_research.company_id does not match lead.company_id.")

        _eligibility = evaluate_qualification_eligibility(validated_research)
        if not _eligibility.allowed:
            _is_insufficient = _eligibility.failure_code == "insufficient_research_data"
            result = _result(
                status=QualificationPipelineStatus.INELIGIBLE,
                lead=validated_lead,
                company_research=validated_research,
                duration_ms=_duration_ms(start),
                failure_category=(
                    QualificationFailureCategory.INSUFFICIENT_RESEARCH_DATA
                    if _is_insufficient
                    else QualificationFailureCategory.INELIGIBLE_RESEARCH_STATUS
                ),
                error_message=(
                    "CompanyResearch has insufficient research data for qualification."
                    if _is_insufficient
                    else f"CompanyResearch status '{validated_research.status}' is not eligible for qualification."
                ),
            )
            _log(
                "ineligible_research",
                execution_id=execution_id,
                stage=stage,
                outcome=result.status,
                lead_id=result.lead_id,
                company_id=result.company_id,
                company_research_id=result.company_research_id,
                research_status=validated_research.status,
                failure_category=result.failure_category,
                duration_ms=result.duration_ms,
            )
            return result

        _log(
            "start",
            execution_id=execution_id,
            stage=stage,
            outcome="accepted",
            lead_id=validated_lead.id,
            company_id=validated_lead.company_id,
            company_research_id=validated_research.id,
            research_status=validated_research.status,
        )

        stage = "qualification"
        company = validated_lead.company
        # Identity safety: ensure the related company matches the lead/research IDs.
        if company.id != validated_lead.company_id:
            raise ValueError("lead.company does not match lead.company_id.")
        payload = run_gemini_qualification(
            company=company,
            company_research=validated_research,
            lead=validated_lead,
            provider=provider,
        )

        stage = "persistence"
        analysis = persist_qualification_analysis(
            lead=validated_lead,
            company_research=validated_research,
            payload=payload,
        )

        result = _result(
            status=QualificationPipelineStatus.COMPLETED,
            lead=validated_lead,
            company_research=validated_research,
            analysis_id=analysis.id,
            ai_score=analysis.ai_score,
            deterministic_score=analysis.deterministic_score,
            final_score=analysis.final_score,
            manual_review_required=payload.manual_review_required,
            manual_review_reasons=payload.manual_review_reasons,
            warnings=payload.warnings,
            provider=analysis.ai_provider,
            model=analysis.ai_model,
            prompt_version=analysis.prompt_version,
            duration_ms=_duration_ms(start),
        )
        _log(
            "completed",
            execution_id=execution_id,
            stage="completed",
            outcome=result.status,
            lead_id=result.lead_id,
            company_id=result.company_id,
            company_research_id=result.company_research_id,
            analysis_id=result.analysis_id,
            provider=result.provider,
            model=result.model,
            prompt_version=result.prompt_version,
            duration_ms=result.duration_ms,
        )
        return result

    except Exception as exc:
        failure_category, error_message = _classify_exception(exc, stage=stage)
        # Preserve safe qualification metadata if qualification succeeded but persistence failed.
        safe_payload = payload if isinstance(payload, QualificationAnalysisPayload) else None
        result = _result(
            status=QualificationPipelineStatus.FAILED,
            lead=lead if isinstance(lead, Lead) else None,
            company_research=company_research if isinstance(company_research, CompanyResearch) else None,
            analysis_id=None,
            ai_score=safe_payload.ai_score if safe_payload else None,
            deterministic_score=None,
            final_score=None,
            manual_review_required=safe_payload.manual_review_required if safe_payload else None,
            manual_review_reasons=safe_payload.manual_review_reasons if safe_payload else (),
            warnings=safe_payload.warnings if safe_payload else (),
            provider=safe_payload.provider if safe_payload else None,
            model=safe_payload.model if safe_payload else None,
            prompt_version=safe_payload.prompt_version if safe_payload else None,
            duration_ms=_duration_ms(start),
            failure_category=failure_category,
            error_message=error_message,
        )
        _log(
            "failed",
            execution_id=execution_id,
            stage=stage,
            outcome=result.status,
            lead_id=result.lead_id,
            company_id=result.company_id,
            company_research_id=result.company_research_id,
            failure_category=failure_category,
            error_type=type(exc).__name__,
            duration_ms=result.duration_ms,
            qualification_completed=bool(safe_payload),
        )
        # Do not swallow silently: we logged and returned an explicit failed result.
        return result
