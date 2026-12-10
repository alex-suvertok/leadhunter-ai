"""API views for leads."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from django.db import IntegrityError, transaction
from django.db.models import Prefetch, QuerySet
from django.shortcuts import get_object_or_404
from rest_framework import mixins, status, viewsets
from rest_framework.authentication import TokenAuthentication
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from apps.companies.models import CompanyResearch
from integrations.qualification.eligibility import evaluate_qualification_eligibility
from integrations.qualification.orchestration import (
    QualificationPipelineStatus,
    run_qualification_pipeline,
)

from .models import Lead, LeadAnalysis, LeadQualificationExecution
from .serializers import (
    LeadDetailSerializer,
    LeadListSerializer,
    LeadQualificationRequestSerializer,
)


IDEMPOTENCY_KEY_MAX_LENGTH = 128
_IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class LeadViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Read-only endpoints for leads, plus authenticated qualification trigger."""

    queryset = Lead.objects.select_related("company").all()

    def get_queryset(self) -> QuerySet[Lead]:
        queryset = Lead.objects.select_related("company").order_by("-updated_at")

        status_filter = self.request.query_params.get("status")
        company_id = self.request.query_params.get("company")
        min_score = self.request.query_params.get("min_score")

        if status_filter:
            queryset = queryset.filter(status=status_filter)
        if company_id:
            queryset = queryset.filter(company_id=company_id)
        if min_score:
            try:
                queryset = queryset.filter(score__gte=int(min_score))
            except ValueError:
                # Ignore invalid filter input and return the unfiltered-by-score queryset.
                pass

        if self.action == "retrieve":
            queryset = queryset.prefetch_related(
                Prefetch("analyses", queryset=LeadAnalysis.objects.order_by("-created_at"))
            )
        return queryset

    def get_serializer_class(self):
        if self.action == "retrieve":
            return LeadDetailSerializer
        if self.action == "qualify":
            return LeadQualificationRequestSerializer
        return LeadListSerializer

    @action(
        detail=True,
        methods=["post"],
        url_path="qualify",
        authentication_classes=[TokenAuthentication],
        permission_classes=[IsAuthenticated],
    )
    def qualify(self, request: Request, pk: str | None = None) -> Response:
        """Trigger qualification pipeline for an explicit Lead + CompanyResearch pair."""
        lead = self.get_object()

        serializer = LeadQualificationRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        company_research_id = serializer.validated_data["company_research_id"]

        idempotency_key = self._get_idempotency_key(request)
        if isinstance(idempotency_key, Response):
            return idempotency_key

        research = get_object_or_404(CompanyResearch, pk=company_research_id)

        preflight_error = self._validate_preflight(lead=lead, research=research)
        if preflight_error is not None:
            return preflight_error

        request_fingerprint = self._request_fingerprint(lead_id=lead.id, company_research_id=research.id)

        claim, conflict_response = self._claim_execution(
            lead=lead,
            research=research,
            idempotency_key=idempotency_key,
            request_fingerprint=request_fingerprint,
        )
        if conflict_response is not None:
            return conflict_response
        assert claim is not None

        # Call pipeline outside DB transaction; the claim row is already persisted.
        result = run_qualification_pipeline(lead=lead, company_research=research, provider=None)
        response_data = self._result_to_response(result=result, lead=lead, research=research)
        http_status = self._status_for_pipeline_result(result)

        claim.status = (
            LeadQualificationExecution.Status.COMPLETED
            if result.status == QualificationPipelineStatus.COMPLETED
            else LeadQualificationExecution.Status.FAILED
        )
        claim.analysis_id = result.analysis_id
        claim.response_payload = response_data
        claim.http_status = http_status
        claim.error_code = result.failure_category
        claim.error_message = result.error_message
        claim.save(
            update_fields=[
                "status",
                "analysis",
                "response_payload",
                "http_status",
                "error_code",
                "error_message",
                "updated_at",
            ]
        )

        return Response(response_data, status=http_status)

    def _get_idempotency_key(self, request: Request) -> str | Response:
        raw = request.headers.get("Idempotency-Key")
        if raw is None:
            return self._error_response(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="missing_idempotency_key",
                message="Idempotency-Key header is required.",
                lead_id=None,
                company_research_id=None,
            )
        key = raw.strip()
        if not key or len(key) > IDEMPOTENCY_KEY_MAX_LENGTH or not _IDEMPOTENCY_KEY_RE.fullmatch(key):
            return self._error_response(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="invalid_idempotency_key",
                message="Idempotency-Key header is invalid.",
                lead_id=None,
                company_research_id=None,
            )
        return key

    def _request_fingerprint(self, *, lead_id: int, company_research_id: int) -> str:
        payload = {"lead_id": lead_id, "company_research_id": company_research_id}
        canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    def _validate_preflight(self, *, lead: Lead, research: CompanyResearch) -> Response | None:
        if research.company_id != lead.company_id:
            return self._error_response(
                status_code=status.HTTP_409_CONFLICT,
                code="identity_mismatch",
                message="CompanyResearch does not belong to the same company as Lead.",
                lead_id=lead.id,
                company_research_id=research.id,
            )
        if research.status != CompanyResearch.Status.SUCCESS:
            return self._error_response(
                status_code=status.HTTP_409_CONFLICT,
                code="ineligible_research_status",
                message=f"CompanyResearch status '{research.status}' is not eligible for qualification.",
                lead_id=lead.id,
                company_research_id=research.id,
            )
        if not evaluate_qualification_eligibility(research).allowed:
            return self._error_response(
                status_code=status.HTTP_409_CONFLICT,
                code="insufficient_research_data",
                message="CompanyResearch has insufficient research data for qualification.",
                lead_id=lead.id,
                company_research_id=research.id,
            )
        return None

    def _claim_execution(
        self,
        *,
        lead: Lead,
        research: CompanyResearch,
        idempotency_key: str,
        request_fingerprint: str,
    ) -> tuple[LeadQualificationExecution | None, Response | None]:
        try:
            with transaction.atomic():
                existing = (
                    LeadQualificationExecution.objects.select_for_update()
                    .filter(idempotency_key=idempotency_key)
                    .first()
                )
                if existing is not None:
                    return None, self._handle_existing_execution(
                        existing=existing,
                        lead=lead,
                        research=research,
                        request_fingerprint=request_fingerprint,
                    )

                # Block competing active execution for same target (even with different key).
                active = (
                    LeadQualificationExecution.objects.select_for_update()
                    .filter(
                        lead=lead,
                        company_research=research,
                        status=LeadQualificationExecution.Status.PROCESSING,
                    )
                    .exists()
                )
                if active:
                    return None, self._error_response(
                        status_code=status.HTTP_409_CONFLICT,
                        code="duplicate_processing_execution",
                        message="A qualification execution is already processing for this lead and research.",
                        lead_id=lead.id,
                        company_research_id=research.id,
                    )

                execution = LeadQualificationExecution.objects.create(
                    lead=lead,
                    company_research=research,
                    idempotency_key=idempotency_key,
                    request_fingerprint=request_fingerprint,
                    status=LeadQualificationExecution.Status.PROCESSING,
                )
                return execution, None
        except IntegrityError:
            # Race: another request created same key or active target claim first.
            existing = LeadQualificationExecution.objects.filter(idempotency_key=idempotency_key).first()
            if existing is not None:
                return None, self._handle_existing_execution(
                    existing=existing,
                    lead=lead,
                    research=research,
                    request_fingerprint=request_fingerprint,
                )
            return None, self._error_response(
                status_code=status.HTTP_409_CONFLICT,
                code="duplicate_processing_execution",
                message="A qualification execution is already processing for this lead and research.",
                lead_id=lead.id,
                company_research_id=research.id,
            )

    def _handle_existing_execution(
        self,
        *,
        existing: LeadQualificationExecution,
        lead: Lead,
        research: CompanyResearch,
        request_fingerprint: str,
    ) -> Response:
        if existing.request_fingerprint != request_fingerprint:
            return self._error_response(
                status_code=status.HTTP_409_CONFLICT,
                code="idempotency_key_conflict",
                message="Idempotency-Key was already used with a different request payload.",
                lead_id=lead.id,
                company_research_id=research.id,
            )

        if existing.status == LeadQualificationExecution.Status.COMPLETED:
            payload = dict(existing.response_payload or {})
            payload.setdefault("status", "completed")
            payload.setdefault("lead_id", existing.lead_id)
            payload.setdefault("company_research_id", existing.company_research_id)
            payload["idempotent_replay"] = True
            return Response(payload, status=status.HTTP_200_OK)

        if existing.status == LeadQualificationExecution.Status.PROCESSING:
            return self._error_response(
                status_code=status.HTTP_409_CONFLICT,
                code="duplicate_processing_execution",
                message="A qualification execution with this Idempotency-Key is already processing.",
                lead_id=lead.id,
                company_research_id=research.id,
            )

        # FAILED: do not silently trigger another Gemini call for same key.
        payload = dict(existing.response_payload or {})
        if payload:
            payload.setdefault("status", "failed")
            payload.setdefault("lead_id", existing.lead_id)
            payload.setdefault("company_research_id", existing.company_research_id)
            payload["idempotent_replay"] = True
            return Response(payload, status=existing.http_status or status.HTTP_500_INTERNAL_SERVER_ERROR)

        return self._error_response(
            status_code=existing.http_status or status.HTTP_500_INTERNAL_SERVER_ERROR,
            code=existing.error_code or "previous_execution_failed",
            message=existing.error_message or "Previous qualification execution failed for this Idempotency-Key.",
            lead_id=existing.lead_id,
            company_research_id=existing.company_research_id,
        )

    def _result_to_response(self, *, result: Any, lead: Lead, research: CompanyResearch) -> dict[str, Any]:
        if result.status == QualificationPipelineStatus.COMPLETED:
            return {
                "status": "completed",
                "lead_id": result.lead_id,
                "company_id": result.company_id,
                "company_research_id": result.company_research_id,
                "analysis_id": result.analysis_id,
                "scores": {
                    "ai": result.ai_score,
                    "deterministic": result.deterministic_score,
                    "final": result.final_score,
                },
                "confidence": None,  # filled below from analysis if available
                "manual_review_required": result.manual_review_required,
                "manual_review_reasons": list(result.manual_review_reasons),
                "warnings": list(result.warnings),
                "provider": result.provider,
                "model": result.model,
                "prompt_version": result.prompt_version,
                "duration_ms": result.duration_ms,
            } | self._confidence_from_analysis(result.analysis_id)

        if result.status == QualificationPipelineStatus.INELIGIBLE:
            return self._error_payload(
                status_label="ineligible",
                code=result.failure_category or "ineligible_research_status",
                message=result.error_message or "Research is not eligible for qualification.",
                lead_id=result.lead_id or lead.id,
                company_research_id=result.company_research_id or research.id,
                extra={"duration_ms": result.duration_ms},
            )

        return self._error_payload(
            status_label="failed",
            code=result.failure_category or "qualification_failed",
            message=result.error_message or "Qualification failed.",
            lead_id=result.lead_id or lead.id,
            company_research_id=result.company_research_id or research.id,
            extra={
                "analysis_id": result.analysis_id,
                "duration_ms": result.duration_ms,
                "provider": result.provider,
                "model": result.model,
                "prompt_version": result.prompt_version,
            },
        )

    def _confidence_from_analysis(self, analysis_id: int | None) -> dict[str, str | None]:
        if not analysis_id:
            return {"confidence": None}
        analysis = LeadAnalysis.objects.filter(pk=analysis_id).only("id", "confidence").first()
        if not analysis or analysis.confidence is None:
            return {"confidence": None}
        return {"confidence": str(analysis.confidence)}

    def _status_for_pipeline_result(self, result: Any) -> int:
        if result.status == QualificationPipelineStatus.COMPLETED:
            return status.HTTP_200_OK
        if result.status == QualificationPipelineStatus.INELIGIBLE:
            return status.HTTP_409_CONFLICT

        category = (result.failure_category or "").lower()
        if category in {"invalid_input", "identity_mismatch", "qualification_input"}:
            return status.HTTP_400_BAD_REQUEST
        if category in {"provider_timeout"}:
            return status.HTTP_504_GATEWAY_TIMEOUT
        if category in {"provider_config", "provider_auth", "provider_quota", "provider_network"}:
            return status.HTTP_503_SERVICE_UNAVAILABLE
        if category in {
            "provider_response",
            "output_validation",
            "semantic_validation",
            "evidence_validation",
        }:
            return status.HTTP_502_BAD_GATEWAY
        if category in {"deterministic_scoring", "persistence", "unexpected"}:
            return status.HTTP_500_INTERNAL_SERVER_ERROR
        return status.HTTP_500_INTERNAL_SERVER_ERROR

    def _error_payload(
        self,
        *,
        status_label: str,
        code: str,
        message: str,
        lead_id: int | None,
        company_research_id: int | None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "status": status_label,
            "error": {"code": code, "message": message},
            "lead_id": lead_id,
            "company_research_id": company_research_id,
        }
        if extra:
            payload.update(extra)
        return payload

    def _error_response(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        lead_id: int | None,
        company_research_id: int | None,
        extra: dict[str, Any] | None = None,
    ) -> Response:
        return Response(
            self._error_payload(
                status_label="failed",
                code=code,
                message=message,
                lead_id=lead_id,
                company_research_id=company_research_id,
                extra=extra,
            ),
            status=status_code,
        )
