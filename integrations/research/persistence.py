"""Persistence and orchestration helpers for website research results."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from django.db import transaction
from django.utils import timezone

from apps.companies.models import Company, CompanyResearch

from .schemas import ResearchResult, ResearchStatus
from .service import WebsiteResearchService


def _json_safe(value: Any) -> Any:
    """Convert dataclasses/other values into JSON-serializable structures."""
    # asdict handles dataclasses; primitives pass through.
    if hasattr(value, "__dataclass_fields__"):
        return asdict(value)
    return value


def _build_page_data(result: ResearchResult) -> dict[str, Any]:
    if result.page is None:
        return {}
    page = asdict(result.page)
    # Do not include raw HTML (not present), keep structured fields only.
    return page


def _build_signals_data(result: ResearchResult) -> dict[str, Any]:
    if result.signals is None:
        # For non-success statuses we still persist an explicit empty structure.
        return {"source_url": result.website_url, "signals": [], "metadata": {"total": 0, "detected": 0, "not_detected": 0, "unknown": 0}}
    if not isinstance(result.signals, dict):
        raise TypeError("ResearchResult.signals must be a dict or None.")
    return result.signals


# Explicit allowlist of non-sensitive metadata fields produced/accepted by research persistence.
# Keep in sync with actual WebsiteResearchService/ResearchResult metadata.
ALLOWED_RESEARCH_METADATA_KEYS = {
    "encoding",
    "bytes_downloaded",
    "final_url",
}


def _sanitize_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Return only explicitly allowed, non-sensitive metadata fields.

    Unknown keys and sensitive keys are discarded. Arbitrary input metadata is never persisted.
    """
    if not metadata:
        return {}
    if not isinstance(metadata, dict):
        raise TypeError("metadata must be a dict.")

    clean: dict[str, Any] = {}
    for key in ALLOWED_RESEARCH_METADATA_KEYS:
        if key in metadata:
            clean[key] = metadata[key]
    return clean


def persist_research_result(
    result: ResearchResult,
    *,
    started_at=None,
    completed_at=None,
    duration_ms: int | None = None,
    metadata: dict[str, Any] | None = None,
) -> CompanyResearch:
    """Persist an in-memory ResearchResult as a CompanyResearch history row."""
    if result.company_id is None:
        raise ValueError("Cannot persist research result without company_id.")

    company = Company.objects.get(pk=result.company_id)

    page_data = _build_page_data(result)
    signals_data = _build_signals_data(result)
    merged_metadata = _sanitize_metadata(result.metadata)
    merged_metadata.update(_sanitize_metadata(metadata))

    error_code = result.error.code if result.error else None
    error_message = result.error.message if result.error else None

    requested_url = result.website_url
    final_url = None
    if result.page and result.page.final_url:
        final_url = result.page.final_url
    elif isinstance(result.metadata, dict):
        final_url = result.metadata.get("final_url")

    with transaction.atomic():
        record = CompanyResearch.objects.create(
            company=company,
            status=result.status.value,
            started_at=started_at,
            completed_at=completed_at,
            duration_ms=duration_ms,
            requested_url=requested_url,
            final_url=final_url,
            page_data=page_data,
            signals=signals_data,
            error_code=error_code,
            error_message=error_message,
            metadata=merged_metadata,
        )
    return record


def research_and_persist_company(
    company: Company,
    *,
    service: WebsiteResearchService | None = None,
) -> CompanyResearch:
    """Run homepage research for a company and persist the result as history."""
    service = service or WebsiteResearchService()
    started_at = timezone.now()
    result = service.research_company(company)
    completed_at = timezone.now()
    duration_ms = max(0, int((completed_at - started_at).total_seconds() * 1000))
    return persist_research_result(
        result,
        started_at=started_at,
        completed_at=completed_at,
        duration_ms=duration_ms,
    )
