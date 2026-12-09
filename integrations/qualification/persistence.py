"""Persistence for validated qualification results (Phase 5.4.1).

This module persists an already-validated QualificationAnalysisPayload and a
deterministic score into LeadAnalysis, then updates a minimal Lead snapshot.
It does not call Gemini, SerpApi, website research, or orchestration.
"""

from __future__ import annotations

import copy
from typing import Any

from django.db import transaction

from apps.companies.models import CompanyResearch
from apps.leads.models import Lead, LeadAnalysis
from integrations.qualification.exceptions import QualificationPersistenceError
from integrations.qualification.scoring import DeterministicScoreResult, calculate_deterministic_score
from integrations.qualification.service import QualificationAnalysisPayload

FINAL_SCORE_POLICY_AI_SCORE_MVP = "ai_score_mvp"


def _err(message: str) -> QualificationPersistenceError:
    return QualificationPersistenceError(message)


def _validate_inputs(
    *,
    lead: Any,
    company_research: Any,
    payload: Any,
) -> tuple[Lead, CompanyResearch, QualificationAnalysisPayload]:
    if not isinstance(lead, Lead):
        raise _err("lead must be a Lead instance.")
    if not isinstance(company_research, CompanyResearch):
        raise _err("company_research must be a CompanyResearch instance.")
    if not isinstance(payload, QualificationAnalysisPayload):
        raise _err("payload must be a QualificationAnalysisPayload instance.")

    if lead.id is None:
        raise _err("lead.id must be set.")
    if company_research.id is None:
        raise _err("company_research.id must be set.")
    if lead.company_id is None:
        raise _err("lead.company_id must be set.")
    if company_research.company_id is None:
        raise _err("company_research.company_id must be set.")

    if payload.lead_id != lead.id:
        raise _err("payload.lead_id does not match lead.id.")
    if payload.company_id != lead.company_id:
        raise _err("payload.company_id does not match lead.company_id.")
    if payload.company_id != company_research.company_id:
        raise _err("payload.company_id does not match company_research.company_id.")
    if payload.company_research_id != company_research.id:
        raise _err("payload.company_research_id does not match company_research.id.")
    if lead.company_id != company_research.company_id:
        raise _err("lead.company_id does not match company_research.company_id.")

    # Evidence envelope is the audit carrier; require dict shape before writes.
    if not isinstance(payload.evidence, dict):
        raise _err("payload.evidence must be a dict.")

    return lead, company_research, payload


def _build_persisted_evidence(
    payload: QualificationAnalysisPayload,
    deterministic: DeterministicScoreResult,
) -> dict[str, Any]:
    # Never mutate DTO evidence.
    evidence = copy.deepcopy(payload.evidence)
    if not isinstance(evidence, dict):
        raise _err("payload.evidence must be a dict.")

    evidence["deterministic"] = deterministic.to_dict()
    evidence["final_score_policy"] = FINAL_SCORE_POLICY_AI_SCORE_MVP
    return evidence


def persist_qualification_analysis(
    *,
    lead: Lead,
    company_research: CompanyResearch,
    payload: QualificationAnalysisPayload,
) -> LeadAnalysis:
    """Persist validated qualification result and update Lead snapshot atomically.

    Behavior (fixed by Phase 5.4.1):
    - validates identity against the exact supplied Lead/CompanyResearch
    - computes deterministic score from the exact supplied CompanyResearch
    - creates a new LeadAnalysis history row (append-only)
    - sets final_score = payload.ai_score (policy: ai_score_mvp)
    - stores deterministic score/breakdown separately
    - updates only Lead.score and Lead.qualification_reason
    - never changes Lead.status or Lead.qualified_at
    """
    validated_lead, validated_research, validated_payload = _validate_inputs(
        lead=lead,
        company_research=company_research,
        payload=payload,
    )

    with transaction.atomic():
        locked_lead = Lead.objects.select_for_update().get(pk=validated_lead.pk)

        # Revalidate identity after lock to avoid race-time substitution/mismatch.
        _validate_inputs(lead=locked_lead, company_research=validated_research, payload=validated_payload)
        if locked_lead.company_id != validated_research.company_id:
            raise _err("lead.company_id does not match company_research.company_id.")

        deterministic = calculate_deterministic_score(validated_research)
        if not isinstance(deterministic, DeterministicScoreResult):
            raise _err("Deterministic scoring returned an invalid result.")

        evidence = _build_persisted_evidence(validated_payload, deterministic)

        analysis = LeadAnalysis.objects.create(
            lead=locked_lead,
            company_research=validated_research,
            ai_score=validated_payload.ai_score,
            deterministic_score=deterministic.score,
            final_score=validated_payload.ai_score,
            confidence=validated_payload.confidence,
            reason=validated_payload.reason,
            opportunities=copy.deepcopy(validated_payload.opportunities),
            evidence=evidence,
            ai_provider=validated_payload.provider,
            ai_model=validated_payload.model,
            prompt_version=validated_payload.prompt_version,
        )

        locked_lead.score = validated_payload.ai_score
        locked_lead.qualification_reason = validated_payload.reason
        locked_lead.save(update_fields=["score", "qualification_reason", "updated_at"])

        return analysis
