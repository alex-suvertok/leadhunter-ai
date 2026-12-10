"""Shared qualification eligibility gate (API + orchestration + direct service).

Only ``status == success`` records proceed to quality evaluation.
``insufficient_data`` quality rejects before any provider call;
``needs_review`` proceeds but forces manual review downstream.
"""

from __future__ import annotations

from dataclasses import dataclass

from apps.companies.models import CompanyResearch
from integrations.research.quality import (
    READINESS_INSUFFICIENT,
    READINESS_NEEDS_REVIEW,
    ResearchQualityResult,
    evaluate_research_quality,
)

FAILURE_INELIGIBLE_RESEARCH_STATUS = "ineligible_research_status"
FAILURE_INSUFFICIENT_RESEARCH_DATA = "insufficient_research_data"


@dataclass(frozen=True, slots=True)
class QualificationEligibility:
    allowed: bool
    readiness: str
    reasons: tuple[str, ...]
    force_manual_review: bool
    failure_code: str | None
    quality: ResearchQualityResult


def evaluate_qualification_eligibility(company_research) -> QualificationEligibility:
    quality = evaluate_research_quality(company_research)
    status = getattr(company_research, "status", None)
    if status != CompanyResearch.Status.SUCCESS:
        return QualificationEligibility(
            allowed=False,
            readiness=quality.readiness,
            reasons=(f"research_status_not_success:{status}",) if status else (),
            force_manual_review=False,
            failure_code=FAILURE_INELIGIBLE_RESEARCH_STATUS,
            quality=quality,
        )
    if quality.readiness == READINESS_INSUFFICIENT:
        return QualificationEligibility(
            allowed=False,
            readiness=quality.readiness,
            reasons=quality.reasons,
            force_manual_review=False,
            failure_code=FAILURE_INSUFFICIENT_RESEARCH_DATA,
            quality=quality,
        )
    return QualificationEligibility(
        allowed=True,
        readiness=quality.readiness,
        reasons=quality.reasons,
        force_manual_review=quality.readiness == READINESS_NEEDS_REVIEW,
        failure_code=None,
        quality=quality,
    )
