"""Trusted qualification input preparation (Phase 5.1.6.2).

This module prepares deterministic, trusted QualificationInput from persisted
Django data. It does not call LLMs, perform HTTP requests, score leads, or
persist analysis results.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Mapping

from pydantic import ValidationError

from apps.companies.models import Company, CompanyResearch
from apps.leads.models import Lead
from integrations.qualification.evidence import (
    _clean_text,
    build_evidence_registry,
    resolve_evidence_ids,
)
from integrations.qualification.exceptions import EvidenceRegistryError, QualificationInputError
from integrations.qualification.schemas import (
    CompanyContext,
    DeterministicSignalInput,
    DiscoveryContext,
    EvidenceRegistryItem,
    QualificationInput,
    QualificationOutput,
    RelevantInternalLink,
    ResearchContext,
    ResearchStatus,
    WebsiteResearchContext,
    WebsiteResearchHeadings,
)
from integrations.qualification.eligibility import evaluate_qualification_eligibility
from integrations.qualification.validators import SemanticValidationResult, validate_qualification_output
from integrations.research.quality import evaluate_research_quality

# Contract-supported baseline limitations (deterministic, system-defined).
LOW_CONFIDENCE_THRESHOLD = 0.60

_BASELINE_RESEARCH_LIMITATIONS: tuple[str, ...] = (
    "homepage_only",
    "no_js_rendering",
    "no_crawling",
    "not_detected_does_not_mean_absent_sitewide",
    "website_content_treated_as_untrusted_data",
)


@dataclass(frozen=True, slots=True)
class PreparedQualificationRequest:
    """Trusted, prepared qualification input and provenance."""

    company_id: int
    lead_id: int | None
    company_research_id: int
    qualification_input: QualificationInput
    evidence_registry: list[EvidenceRegistryItem]
    signal_evidence_payload: dict[str, list[dict[str, Any]]]
    research_quality: str = "ready"


@dataclass(frozen=True, slots=True)
class QualificationAnalysisPayload:
    """Validated qualification result mapped for future persistence (no DB writes)."""

    lead_id: int
    company_id: int
    company_research_id: int

    ai_score: int
    confidence: Decimal
    reason: str

    opportunities: list[dict[str, Any]]
    evidence: dict[str, Any]

    manual_review_required: bool
    manual_review_reasons: list[str]
    warnings: list[str]

    provider: str | None
    model: str | None
    prompt_version: str | None


def _err(field: str, message: str) -> QualificationInputError:
    return QualificationInputError(f"{field}: {message}")


def _require_mapping(value: Any, *, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _err(field, "must be an object/dict")
    return value


def _optional_str(value: Any, *, field: str, max_len: int | None = None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise _err(field, "must be a string or null")
    cleaned = " ".join(value.replace("\xa0", " ").split()).strip()
    if not cleaned:
        return None
    if max_len is not None and len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip()
    return cleaned or None


def _optional_raw_str(value: Any, *, field: str) -> str | None:
    # For URL fields we preserve original string content (trim only) and let schema validate.
    if value is None:
        return None
    if not isinstance(value, str):
        raise _err(field, "must be a string or null")
    cleaned = value.strip()
    return cleaned or None


def _deterministic_limitations(research_status: str) -> list[str]:
    # Baseline limitations are always included; they describe system behavior.
    limitations = list(_BASELINE_RESEARCH_LIMITATIONS)
    # Non-success statuses remain explicit research limitations; do not imply poor lead.
    if research_status in {"failed", "blocked", "unsupported"}:
        limitations.append(f"research_status_{research_status}")
    # Deduplicate deterministically while preserving order.
    seen: set[str] = set()
    out: list[str] = []
    for item in limitations:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _build_company_context(
    company: Company,
    *,
    lead: Lead | None,
    source_types: list[str],
) -> CompanyContext:
    discovery = None
    if source_types:
        discovery = DiscoveryContext(category=None, query=None, source_types=source_types)

    return CompanyContext(
        company_id=company.id,
        lead_id=lead.id if lead is not None else None,
        name=company.name,
        domain=company.domain,
        website=company.website,
        country=company.country,
        industry=company.industry,
        description=company.description,
        discovery=discovery,
    )


def _build_research_context(company_research: CompanyResearch) -> ResearchContext:
    researched_at = None
    ts = company_research.completed_at or company_research.created_at
    if ts is not None:
        researched_at = ts.isoformat()

    status = company_research.status
    try:
        status_enum = ResearchStatus(status)
    except ValueError as exc:
        raise _err("company_research.status", f"unsupported research status '{status}'") from exc

    return ResearchContext(
        company_research_id=company_research.id,
        research_status=status_enum,
        inspected_url=company_research.requested_url,
        final_url=company_research.final_url,
        researched_at=researched_at,
        limitations=_deterministic_limitations(status_enum.value),
    )


def _map_internal_links(value: Any, *, field: str) -> list[RelevantInternalLink]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _err(field, "must be a list of URL strings")
    links: list[RelevantInternalLink] = []
    seen_urls: set[str] = set()
    for idx, item in enumerate(value):
        item_field = f"{field}[{idx}]"
        if not isinstance(item, str):
            raise _err(item_field, "must be a string URL")
        url = item.strip()
        if not url:
            continue
        if len(url) > 500:
            raise _err(item_field, "URL exceeds 500 chars")
        if url in seen_urls:
            continue
        seen_urls.add(url)
        links.append(RelevantInternalLink(url=url, label_hint=None))
        if len(links) >= 30:
            break
    return links


def _map_headings(value: Any, *, field: str, max_items: int) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise _err(field, "must be a list of strings")
    out: list[str] = []
    for idx, item in enumerate(value):
        item_field = f"{field}[{idx}]"
        if not isinstance(item, str):
            raise _err(item_field, "must be a string")
        cleaned = " ".join(item.replace("\xa0", " ").split()).strip()
        if not cleaned:
            continue
        if len(cleaned) > 120:
            cleaned = cleaned[:120].rstrip()
        if not cleaned:
            continue
        out.append(cleaned)
        if len(out) >= max_items:
            break
    return out


def _build_website_research(
    company_research: CompanyResearch,
) -> WebsiteResearchContext | None:
    status = company_research.status
    page_data = company_research.page_data

    if page_data is None:
        page_data = {}
    if not isinstance(page_data, dict):
        raise _err("company_research.page_data", "must be an object/dict")

    has_usable_page = bool(page_data)
    if not has_usable_page:
        # Non-success/empty research may have no usable page.
        if status in {"failed", "blocked", "unsupported", "success"}:
            return None
        return None

    # Known parser/research fields only; ignore no other arbitrary metadata by not mapping it.
    # Cap to 200 so values fit EvidenceRegistryItem.content max (200) without
    # silent registry truncation. Schema allows up to 200/300, but registry evidence
    # items are capped at 200; we select deterministically at preparation time.
    title = _optional_str(page_data.get("title"), field="company_research.page_data.title", max_len=200)
    meta_description = _optional_str(
        page_data.get("meta_description"),
        field="company_research.page_data.meta_description",
        max_len=200,
    )

    h1 = _map_headings(page_data.get("h1"), field="company_research.page_data.h1", max_items=10)
    h2 = _map_headings(page_data.get("h2"), field="company_research.page_data.h2", max_items=20)

    visible_text_excerpt = _optional_str(
        page_data.get("visible_text"),
        field="company_research.page_data.visible_text",
        max_len=4000,
    )

    relevant_internal_links = _map_internal_links(
        page_data.get("internal_links"),
        field="company_research.page_data.internal_links",
    )

    return WebsiteResearchContext(
        title=title,
        meta_description=meta_description,
        headings=WebsiteResearchHeadings(h1=h1, h2=h2),
        visible_text_excerpt=visible_text_excerpt,
        relevant_internal_links=relevant_internal_links,
    )


def _normalize_signal_evidence_item(raw: Any, *, field: str) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        raise _err(field, "must be an object/dict")
    kind = raw.get("kind")
    value = raw.get("value")
    source_url = raw.get("source_url")

    if kind is not None and not isinstance(kind, str):
        raise _err(f"{field}.kind", "must be a string or null")
    if value is None:
        return None
    if not isinstance(value, str):
        raise _err(f"{field}.value", "must be a string")
    cleaned_value = _clean_text(value)
    if not cleaned_value:
        return None
    if source_url is not None and not isinstance(source_url, str):
        raise _err(f"{field}.source_url", "must be a string or null")
    cleaned_source = source_url.strip() if isinstance(source_url, str) and source_url.strip() else None

    return {
        "kind": kind.strip().lower() if isinstance(kind, str) and kind.strip() else None,
        "value": cleaned_value,
        "source_url": cleaned_source,
    }


def _extract_signals(
    company_research: CompanyResearch,
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Return (deterministic_signal_summaries_without_ids, trusted_signal_evidence_payload)."""
    raw_signals = company_research.signals
    if raw_signals is None:
        raw_signals = {}
    if not isinstance(raw_signals, dict):
        raise _err("company_research.signals", "must be an object/dict")

    signal_items = raw_signals.get("signals", [])
    if signal_items is None:
        signal_items = []
    if not isinstance(signal_items, list):
        raise _err("company_research.signals.signals", "must be a list")

    summaries: list[dict[str, Any]] = []
    evidence_payload: dict[str, list[dict[str, Any]]] = {}
    seen_keys: set[str] = set()

    for idx, raw in enumerate(signal_items):
        field = f"company_research.signals.signals[{idx}]"
        if not isinstance(raw, dict):
            raise _err(field, "must be an object/dict")

        key = raw.get("key")
        category = raw.get("category")
        status = raw.get("status")
        confidence = raw.get("confidence")
        if not isinstance(key, str) or not key.strip():
            raise _err(f"{field}.key", "must be a non-empty string")
        key = key.strip()
        if key in seen_keys:
            # Persisted structure should not contain duplicates; reject ambiguity.
            raise _err(f"{field}.key", f"duplicate signal key '{key}'")
        seen_keys.add(key)

        if not isinstance(category, str) or not category.strip():
            raise _err(f"{field}.category", "must be a non-empty string")
        if not isinstance(status, str) or not status.strip():
            raise _err(f"{field}.status", "must be a non-empty string")
        if not isinstance(confidence, str) or not confidence.strip():
            raise _err(f"{field}.confidence", "must be a non-empty string")

        summaries.append(
            {
                "signal_key": key,
                "category": category.strip(),
                "status": status.strip(),
                "confidence": confidence.strip(),
                "evidence_ids": [],  # aligned after registry build
            }
        )

        evidence_items = raw.get("evidence", [])
        if evidence_items is None:
            evidence_items = []
        if not isinstance(evidence_items, list):
            raise _err(f"{field}.evidence", "must be a list")
        normalized_items: list[dict[str, Any]] = []
        for eidx, ev in enumerate(evidence_items):
            normalized = _normalize_signal_evidence_item(ev, field=f"{field}.evidence[{eidx}]")
            if normalized is not None:
                normalized_items.append(normalized)
        evidence_payload[key] = normalized_items

    return summaries, evidence_payload


def _evidence_tuple_from_payload_item(item: Mapping[str, Any]) -> tuple[str, str, str]:
    # Mirrors builder behavior closely: type/source_url/content normalization.
    kind = str(item.get("kind") or "").strip().lower() or None
    value = _clean_text(str(item.get("value") or ""))
    source_url = item.get("source_url")
    source_url_norm = source_url.strip() if isinstance(source_url, str) and source_url.strip() else ""
    # Reconstruct type as builder does.
    ev_type = "signal_evidence"
    if kind in {"url", "internal_link"}:
        # Builder may classify URL as internal/external_link based on inspected host.
        # We cannot know host classification here without duplicating logic; instead
        # we match by content/source_url against built registry items below.
        ev_type = "url"
    elif kind == "external_link":
        ev_type = "external_link"
    elif kind == "title":
        ev_type = "page_title"
    elif kind == "meta":
        ev_type = "meta_description"
    elif kind == "heading":
        ev_type = "heading"
    elif kind == "text":
        ev_type = "visible_text"
    return (ev_type, source_url_norm, value)


def _align_signal_evidence_ids(
    *,
    summaries: list[dict[str, Any]],
    signal_evidence_payload: dict[str, list[dict[str, Any]]],
    registry: list[EvidenceRegistryItem],
) -> list[DeterministicSignalInput]:
    """Align summary evidence_ids to IDs actually present in final registry.

    Handles global deduplication (type,source_url,content): the same evidence tuple
    may survive once in registry (possibly under another signal's namespace). In that
    case we reference the existing registry ID, preserving global dedup and avoiding
    nonexistent IDs.
    """
    # Index registry by (type, source_url, content) -> first ID.
    by_tuple: dict[tuple[str, str, str], str] = {}
    for item in registry:
        key = (item.type.value, (item.source_url or "").strip(), item.content.strip())
        if key not in by_tuple:
            by_tuple[key] = item.id

    # Also index by (source_url, content) for URL-kind items where builder may classify
    # as internal_link or external_link depending on host.
    by_source_content: dict[tuple[str, str], list[str]] = {}
    for item in registry:
        k = ((item.source_url or "").strip(), item.content.strip())
        by_source_content.setdefault(k, []).append(item.id)

    aligned: list[DeterministicSignalInput] = []
    for summary in summaries:
        signal_key = summary["signal_key"]
        payload_items = signal_evidence_payload.get(signal_key, [])
        ids: list[str] = []
        for raw in payload_items:
            kind = str(raw.get("kind") or "").strip().lower() or None
            content = _clean_text(str(raw.get("value") or ""))
            if not content:
                continue
            source_url = raw.get("source_url")
            source_url_norm = source_url.strip() if isinstance(source_url, str) and source_url.strip() else ""

            resolved_id: str | None = None
            # Try exact expected type first.
            if kind in {"url", "internal_link"}:
                # Builder classifies URL as internal_link or external_link.
                for candidate_type in ("internal_link", "external_link", "signal_evidence"):
                    resolved_id = by_tuple.get((candidate_type, source_url_norm, content))
                    if resolved_id:
                        break
                if not resolved_id:
                    # Fallback: same source/content regardless of type (safe because tuple was deduped globally).
                    for candidate in by_source_content.get((source_url_norm, content), []):
                        resolved_id = candidate
                        break
            elif kind == "external_link":
                resolved_id = by_tuple.get(("external_link", source_url_norm, content))
            elif kind == "title":
                resolved_id = by_tuple.get(("page_title", source_url_norm, content))
            elif kind == "meta":
                resolved_id = by_tuple.get(("meta_description", source_url_norm, content))
            elif kind == "heading":
                resolved_id = by_tuple.get(("heading", source_url_norm, content))
            elif kind == "text":
                resolved_id = by_tuple.get(("visible_text", source_url_norm, content))
            else:
                resolved_id = by_tuple.get(("signal_evidence", source_url_norm, content))

            if resolved_id is None:
                # As a final safe fallback, look for same (source_url, content) with signal_evidence-compatible types.
                for candidate_type in ("signal_evidence", "visible_text", "page_title", "meta_description", "heading", "internal_link", "external_link"):
                    resolved_id = by_tuple.get((candidate_type, source_url_norm, content))
                    if resolved_id:
                        break

            if resolved_id is None:
                raise QualificationInputError(
                    f"deterministic_signals[{signal_key}].evidence_ids: "
                    f"no registry ID found for trusted signal evidence (kind={kind!r}, source_url={source_url_norm!r})"
                )
            if resolved_id not in ids:
                ids.append(resolved_id)

        # Ensure every assigned ID resolves in the final registry.
        try:
            resolve_evidence_ids(ids, registry)
        except EvidenceRegistryError as exc:
            raise QualificationInputError(
                f"deterministic_signals[{signal_key}].evidence_ids: aligned IDs do not resolve: {exc}"
            ) from exc

        aligned.append(
            DeterministicSignalInput(
                signal_key=signal_key,
                category=summary["category"],
                status=summary["status"],
                confidence=summary["confidence"],
                evidence_ids=ids,
            )
        )
    return aligned


def _collect_source_types(company: Company) -> list[str]:
    """Collect deterministic source types from related CompanySource rows.

    This may perform a DB query; call only from prepare_qualification_request (not pure helpers).
    """
    try:
        values = company.sources.values_list("source_type", flat=True)
    except Exception:
        return []
    cleaned = []
    for value in values:
        if isinstance(value, str) and value.strip():
            cleaned.append(value.strip())
    # deterministic dedupe + stable sort
    return sorted(set(cleaned))


def prepare_qualification_request(
    *,
    company: Company,
    company_research: CompanyResearch,
    lead: Lead | None = None,
) -> PreparedQualificationRequest:
    """Prepare trusted QualificationInput from persisted Django data.

    Boundaries:
    - Uses one explicit CompanyResearch record only.
    - No DB writes, no HTTP, no LLM, no scoring.
    - No implicit latest-research selection.
    """
    if not isinstance(company, Company):
        raise QualificationInputError("company: must be a Company instance")
    if not isinstance(company_research, CompanyResearch):
        raise QualificationInputError("company_research: must be a CompanyResearch instance")
    if lead is not None and not isinstance(lead, Lead):
        raise QualificationInputError("lead: must be a Lead instance or None")

    if company.id is None or company_research.company_id is None:
        raise QualificationInputError("company/company_research: IDs must be present")
    if company_research.company_id != company.id:
        raise QualificationInputError(
            "company_research.company_id does not match company.id "
            f"({company_research.company_id} != {company.id})"
        )
    if lead is not None:
        if lead.company_id is None:
            raise QualificationInputError("lead.company_id must be present")
        if lead.company_id != company.id:
            raise QualificationInputError(
                f"lead.company_id does not match company.id ({lead.company_id} != {company.id})"
            )

    source_types = _collect_source_types(company)
    company_context = _build_company_context(company, lead=lead, source_types=source_types)
    research_context = _build_research_context(company_research)
    website_research = _build_website_research(company_research)
    signal_summaries, signal_evidence_payload = _extract_signals(company_research)

    # Build skeleton input for registry generation (evidence_registry empty; IDs aligned after build).
    skeleton = QualificationInput(
        schema_version="ai-qualification-input.v1",
        analysis_type="lead_qualification_v1",
        company_context=company_context,
        website_research=website_research,
        deterministic_signals=[
            DeterministicSignalInput(**{**summary, "evidence_ids": []}) for summary in signal_summaries
        ],
        research_context=research_context,
        evidence_registry=[],
    )

    registry = build_evidence_registry(skeleton, signal_evidence=signal_evidence_payload)
    aligned_signals = _align_signal_evidence_ids(
        summaries=signal_summaries,
        signal_evidence_payload=signal_evidence_payload,
        registry=registry,
    )

    final_input = QualificationInput(
        schema_version="ai-qualification-input.v1",
        analysis_type="lead_qualification_v1",
        company_context=company_context,
        website_research=website_research,
        deterministic_signals=aligned_signals,
        research_context=research_context,
        evidence_registry=registry,
    )

    # Safety: ensure all signal evidence IDs resolve.
    for sig in final_input.deterministic_signals:
        resolve_evidence_ids(sig.evidence_ids, final_input.evidence_registry)

    return PreparedQualificationRequest(
        company_id=company.id,
        lead_id=lead.id if lead is not None else None,
        company_research_id=company_research.id,
        qualification_input=final_input,
        evidence_registry=list(final_input.evidence_registry),
        signal_evidence_payload=signal_evidence_payload,
        research_quality=evaluate_research_quality(company_research).readiness,
    )


def serialize_qualification_input(input_obj: QualificationInput) -> dict[str, Any]:
    """Serialize a validated QualificationInput to JSON-safe Python data."""
    if not isinstance(input_obj, QualificationInput):
        raise QualificationInputError("input_obj: must be a validated QualificationInput instance")
    try:
        # Ensure strict schema validity before serialization.
        validated = QualificationInput.model_validate(input_obj.model_dump(mode="python"))
    except ValidationError as exc:
        raise QualificationInputError(f"input_obj: invalid QualificationInput: {exc}") from exc
    return validated.model_dump(mode="json")


def validate_provider_output(
    output: QualificationOutput | dict[str, Any],
    prepared: PreparedQualificationRequest,
) -> SemanticValidationResult:
    """Validate provider output against one exact prepared qualification request.

    Uses the exact trusted input and evidence registry from `prepared` to prevent
    cross-company/cross-research evidence validation mistakes.
    """
    if not isinstance(prepared, PreparedQualificationRequest):
        raise QualificationInputError("prepared: must be a PreparedQualificationRequest instance")

    return validate_qualification_output(
        output,
        prepared.qualification_input,
        registry=prepared.evidence_registry,
    )


def build_analysis_payload(
    validated: SemanticValidationResult,
    prepared: PreparedQualificationRequest,
    *,
    provider: str | None = None,
    model: str | None = None,
    prompt_version: str | None = None,
) -> QualificationAnalysisPayload:
    """Map validated qualification result to a persistence-ready DTO (no DB writes)."""
    if not isinstance(validated, SemanticValidationResult):
        raise QualificationInputError("validated: must be a SemanticValidationResult instance")
    if not isinstance(prepared, PreparedQualificationRequest):
        raise QualificationInputError("prepared: must be a PreparedQualificationRequest instance")
    if prepared.lead_id is None:
        raise QualificationInputError("prepared.lead_id is required for analysis payload mapping")
    if prepared.company_id is None or prepared.company_research_id is None:
        raise QualificationInputError("prepared.company_id and prepared.company_research_id are required")

    for name, value in (("provider", provider), ("model", model), ("prompt_version", prompt_version)):
        if value is not None and not isinstance(value, str):
            raise QualificationInputError(f"{name}: must be a string or None")

    output = validated.output
    resolved_evidence = {
        evidence_id: item.model_dump(mode="json")
        for evidence_id, item in validated.resolved_evidence.items()
    }
    evidence_registry = [item.model_dump(mode="json") for item in prepared.evidence_registry]

    # Deterministic manual-review rules (cannot be overridden by the model).
    effective_manual_review_required = bool(validated.manual_review_required)
    effective_manual_review_reasons: list[str] = []
    for _reason in validated.manual_review_reasons:
        if _reason not in effective_manual_review_reasons:
            effective_manual_review_reasons.append(_reason)

    def _force_review(code: str) -> None:
        nonlocal effective_manual_review_required
        effective_manual_review_required = True
        if code not in effective_manual_review_reasons:
            effective_manual_review_reasons.append(code)

    if getattr(prepared, "research_quality", "ready") == "needs_review":
        _force_review("research_quality_needs_review")
    if float(output.lead_qualification.confidence) < LOW_CONFIDENCE_THRESHOLD:
        _force_review("low_confidence")
    for _idx, _opp in enumerate(output.automation_opportunities):
        if _opp.basis.value == "inference" and _opp.validation_needed is not True:
            _force_review(f"opportunity[{_idx}]:inference_without_validation")
        if _opp.basis.value == "observed" and len(_opp.evidence_ids) == 1:
            _force_review(f"opportunity[{_idx}]:single_evidence_observed")

    evidence_envelope: dict[str, Any] = {
        "company_research_id": prepared.company_research_id,
        "source": {
            "company_research_id": prepared.company_research_id,
            "company_id": prepared.company_id,
            "lead_id": prepared.lead_id,
        },
        "resolved_evidence": resolved_evidence,
        "evidence_registry": evidence_registry,
        "manual_review": {
            "required": effective_manual_review_required,
            "reasons": list(effective_manual_review_reasons),
        },
        "warnings": list(validated.warnings),
    }

    opportunities = [item.model_dump(mode="json") for item in output.automation_opportunities]

    confidence = Decimal(str(output.lead_qualification.confidence))

    return QualificationAnalysisPayload(
        lead_id=prepared.lead_id,
        company_id=prepared.company_id,
        company_research_id=prepared.company_research_id,
        ai_score=output.lead_qualification.ai_score,
        confidence=confidence,
        reason=output.reasoning_summary,
        opportunities=opportunities,
        evidence=evidence_envelope,
        manual_review_required=effective_manual_review_required,
        manual_review_reasons=list(effective_manual_review_reasons),
        warnings=list(validated.warnings),
        provider=provider,
        model=model,
        prompt_version=prompt_version,
    )


def run_gemini_qualification(
    *,
    company: Company,
    company_research: CompanyResearch,
    lead: Lead | None = None,
    provider: Any | None = None,
) -> QualificationAnalysisPayload:
    """Run provider-agnostic qualification flow with Gemini adapter.

    Flow:
    eligibility gate -> prepare_qualification_request -> Gemini provider
    -> validate_provider_output -> build_analysis_payload
    """
    _decision = evaluate_qualification_eligibility(company_research)
    if not _decision.allowed:
        if _decision.failure_code == "insufficient_research_data":
            raise QualificationInputError(
                "company_research: insufficient research data for qualification "
                f"(research_quality={_decision.readiness})"
            )
        raise QualificationInputError(
            "company_research: research status is not eligible for qualification "
            f"(status={getattr(company_research, 'status', None)!r})"
        )
    prepared = prepare_qualification_request(
        company=company,
        company_research=company_research,
        lead=lead,
    )

    if provider is None:
        # Local import to avoid hard dependency at module import time.
        from integrations.qualification.providers.gemini import GeminiQualificationProvider

        provider = GeminiQualificationProvider()

    result = provider.qualify(prepared)
    validated = validate_provider_output(result.output, prepared)
    return build_analysis_payload(
        validated,
        prepared,
        provider=getattr(result, "provider", None),
        model=getattr(result, "model", None),
        prompt_version=getattr(result, "prompt_version", None),
    )
