"""Read-only reporting helpers for qualification diagnostics.

This module must not perform provider calls, DB writes, or mutate qualification
business logic. It only maps already-obtained DTO objects to sanitized,
JSON-serializable diagnostic reports.
"""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
from decimal import Decimal
from typing import Any, Mapping

from integrations.qualification.service import QualificationAnalysisPayload


def _json_safe(value: Any) -> Any:
    """Convert common non-JSON-native values to JSON-safe primitives."""
    if isinstance(value, Decimal):
        # Preserve numeric meaning without float rounding surprises.
        return float(value)
    if is_dataclass(value) and not isinstance(value, type):
        return _json_safe(asdict(value))
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    # Fallback for defensive JSON serialization (e.g. UUID/datetime in unexpected inputs).
    return str(value)


def _safe_count(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return len(value)
    except TypeError:
        return None


def _evidence_summary(evidence: Any) -> dict[str, Any] | None:
    if not isinstance(evidence, Mapping):
        return None

    resolved = evidence.get("resolved_evidence")
    registry = evidence.get("evidence_registry")
    manual_review = evidence.get("manual_review")
    source = evidence.get("source")

    resolved_fields_count: int | None = None
    if isinstance(resolved, Mapping):
        try:
            resolved_fields_count = sum(len(v) for v in resolved.values() if hasattr(v, "__len__"))
        except Exception:
            resolved_fields_count = None

    manual_review_reasons_count: int | None = None
    if isinstance(manual_review, Mapping):
        reasons = manual_review.get("reasons")
        manual_review_reasons_count = _safe_count(reasons)

    source_keys = sorted(str(k) for k in source.keys()) if isinstance(source, Mapping) else None

    return {
        "company_research_id": evidence.get("company_research_id"),
        "evidence_registry_count": _safe_count(registry),
        "resolved_evidence_count": _safe_count(resolved) if isinstance(resolved, Mapping) else None,
        "resolved_fields_count": resolved_fields_count,
        "manual_review_reasons_count": manual_review_reasons_count,
        "source_keys": source_keys,
    }


def build_qualification_run_report(
    payload: QualificationAnalysisPayload,
    *,
    duration_seconds: float | None = None,
    error: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a sanitized, JSON-serializable report from a qualification DTO.

    Uses only actual QualificationAnalysisPayload attributes. Does not access
    provider responses, prompts, raw evidence payloads, or nonexistent fields.
    """
    # Intentionally access only known DTO attributes (no payload.output).
    opportunities = payload.opportunities
    evidence = payload.evidence
    warnings = payload.warnings

    report: dict[str, Any] = {
        "company_id": payload.company_id,
        "company_research_id": payload.company_research_id,
        "lead_id": payload.lead_id,
        "provider": payload.provider,
        "model": payload.model,
        "prompt_version": payload.prompt_version,
        "ai_score": payload.ai_score,
        "confidence": payload.confidence,
        "opportunities_count": _safe_count(opportunities),
        "business_type": "not_available",  # not present on QualificationAnalysisPayload
        "manual_review_required": payload.manual_review_required,
        "evidence_summary": _evidence_summary(evidence),
        "warnings": list(warnings) if warnings is not None else [],
        "duration_seconds": duration_seconds,
        "success": error is None,
        "error": dict(error) if isinstance(error, Mapping) else error,
    }
    return _json_safe(report)
