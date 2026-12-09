"""Deterministic Evidence Registry builder/resolver for AI qualification.

This module is pure data-transform logic (no DB, no HTTP, no LLM).
It follows docs/AI_QUALIFICATION_CONTRACT.md and qualification schemas.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from integrations.qualification.exceptions import EvidenceRegistryError
from integrations.qualification.schemas import (
    EvidenceOrigin,
    EvidenceRegistryItem,
    EvidenceType,
    QualificationInput,
)


MAX_EVIDENCE_REGISTRY_ITEMS = 120
MAX_EVIDENCE_CONTENT_CHARS = 200


def _clean_text(value: str | None) -> str:
    """Normalize whitespace without inventing semantic content.

    Does NOT silently truncate to max length: contract/content-length conflicts must
    be surfaced by validation (no undocumented transformation).
    """
    return " ".join((value or "").replace("\xa0", " ").split()).strip()


def _chunk_visible_text(text: str, *, max_len: int = MAX_EVIDENCE_CONTENT_CHARS) -> list[str]:
    """Split normalized visible text into deterministic, non-overlapping chunks.

    Rules (contract-aligned):
    - Input is expected to be already normalized by _clean_text().
    - Max chunk length: max_len (200).
    - Prefer last whitespace boundary within final 40 chars of the chunk.
    - If no suitable whitespace boundary exists, split exactly at max_len.
    - Skip only separator whitespace between chunks.
    - Preserve all normalized non-whitespace content.
    - No overlap, no truncation.
    """
    normalized = _clean_text(text)
    if not normalized:
        return []
    if len(normalized) <= max_len:
        return [normalized]

    chunks: list[str] = []
    start = 0
    n = len(normalized)
    window = 40
    while start < n:
        remaining = n - start
        if remaining <= max_len:
            chunk = normalized[start:].strip()
            if chunk:
                chunks.append(chunk)
            break

        hard_end = start + max_len
        # Prefer last whitespace boundary within final 40 chars of this chunk.
        boundary_start = max(start + 1, hard_end - window)
        split_at = None
        for i in range(hard_end - 1, boundary_start - 1, -1):
            if normalized[i].isspace():
                split_at = i
                break

        if split_at is None:
            # No suitable whitespace boundary; split exactly at max_len.
            chunk = normalized[start:hard_end]
            if chunk:
                chunks.append(chunk)
            start = hard_end
        else:
            chunk = normalized[start:split_at].rstrip()
            if chunk:
                chunks.append(chunk)
            # Skip separator whitespace between chunks only.
            start = split_at
            while start < n and normalized[start].isspace():
                start += 1
    return chunks


def _safe_source_url(*candidates: str | None) -> str | None:
    for value in candidates:
        if not value:
            continue
        cleaned = value.strip()
        if cleaned:
            return cleaned
    return None


def _signal_evidence_type(kind: str | None) -> EvidenceType:
    mapping = {
        "title": EvidenceType.PAGE_TITLE,
        "meta": EvidenceType.META_DESCRIPTION,
        "heading": EvidenceType.HEADING,
        "text": EvidenceType.VISIBLE_TEXT,
        "url": EvidenceType.INTERNAL_LINK,  # may be adjusted by caller when external is known
    }
    return mapping.get((kind or "").strip().lower(), EvidenceType.SIGNAL_EVIDENCE)


def _is_external_url(url: str | None, *, inspected_host: str | None) -> bool:
    if not url or not inspected_host:
        return False
    try:
        host = (urlsplit(url).hostname or "").lower().strip()
    except ValueError:
        return False
    if not host:
        return False
    inspected = inspected_host.lower().strip()
    return host != inspected and host != f"www.{inspected}" and inspected != f"www.{host}"


def _normalized_source_url(value: str | None) -> str:
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _normalized_content(value: str | None) -> str:
    return (value or "").strip()


def _dedup_key(item: EvidenceRegistryItem) -> tuple[str, str, str]:
    """Contract dedup key: max 1 item per (type, source_url, content) tuple."""
    return (
        item.type.value,
        _normalized_source_url(item.source_url),
        _normalized_content(item.content),
    )


def _registry_item(
    *,
    item_id: str,
    origin: EvidenceOrigin,
    evidence_type: EvidenceType,
    content: str | None,
    source_url: str | None,
    signal_key: str | None = None,
    namespace_hint: str | None = None,
) -> EvidenceRegistryItem | None:
    cleaned = _clean_text(content)
    if not cleaned:
        return None
    if len(cleaned) > MAX_EVIDENCE_CONTENT_CHARS:
        raise EvidenceRegistryError(
            f"Evidence content for '{item_id}' exceeds {MAX_EVIDENCE_CONTENT_CHARS} chars "
            f"({len(cleaned)}). Contract allows visible_text_excerpt up to 4000 chars but "
            f"EvidenceRegistryItem.content max is 200; no documented truncation/chunking rule "
            f"exists for this phase, so the input must be reduced before registry build."
        )
    item = EvidenceRegistryItem(
        id=item_id,
        source_url=source_url.strip() if isinstance(source_url, str) and source_url.strip() else None,
        type=evidence_type,
        content=cleaned,
        signal_key=signal_key,
        origin=origin,
    )
    # Internal-only hint for post-dedup ID namespace assignment (not serialized).
    if namespace_hint is not None:
        setattr(item, "_namespace_hint", namespace_hint)
    return item


def _format_item_id(item: EvidenceRegistryItem, index: int) -> str:
    namespace = _id_namespace(item)
    if namespace[0] == "signal":
        return f"signal:{namespace[1]}:{index}"
    if namespace[0] == "page":
        return f"page:{namespace[1]}:{index}"
    if namespace[0] == "research":
        return f"research:{namespace[1]}:{index}"
    raise EvidenceRegistryError(f"Unsupported ID namespace: {namespace!r}")


def _iter_page_items(qualification_input: QualificationInput) -> list[EvidenceRegistryItem]:
    """Build page-field evidence items with stable placeholder IDs.

    Final sequential IDs are assigned after deduplication.
    """
    items: list[EvidenceRegistryItem] = []
    wr = qualification_input.website_research
    if wr is None:
        return items

    source_url = _safe_source_url(
        qualification_input.research_context.final_url,
        qualification_input.research_context.inspected_url,
    )

    if wr.title:
        item = _registry_item(
            item_id="page:title:__tmp__",
            origin=EvidenceOrigin.PAGE_FIELD,
            evidence_type=EvidenceType.PAGE_TITLE,
            content=wr.title,
            source_url=source_url,
        )
        if item:
            items.append(item)

    if wr.meta_description:
        item = _registry_item(
            item_id="page:meta_description:__tmp__",
            origin=EvidenceOrigin.PAGE_FIELD,
            evidence_type=EvidenceType.META_DESCRIPTION,
            content=wr.meta_description,
            source_url=source_url,
        )
        if item:
            items.append(item)

    for heading in wr.headings.h1:
        item = _registry_item(
            item_id="page:h1:__tmp__",
            origin=EvidenceOrigin.PAGE_FIELD,
            evidence_type=EvidenceType.HEADING,
            content=heading,
            source_url=source_url,
            namespace_hint="h1",
        )
        if item:
            items.append(item)

    for heading in wr.headings.h2:
        item = _registry_item(
            item_id="page:h2:__tmp__",
            origin=EvidenceOrigin.PAGE_FIELD,
            evidence_type=EvidenceType.HEADING,
            content=heading,
            source_url=source_url,
            namespace_hint="h2",
        )
        if item:
            items.append(item)

    # Deterministic visible-text chunking (contract-aligned): 4000-char excerpt input
    # is represented as sequential 200-char-max EvidenceRegistryItem.content chunks.
    if wr.visible_text_excerpt:
        for chunk in _chunk_visible_text(wr.visible_text_excerpt, max_len=MAX_EVIDENCE_CONTENT_CHARS):
            item = _registry_item(
                item_id="page:visible_text:__tmp__",
                origin=EvidenceOrigin.PAGE_FIELD,
                evidence_type=EvidenceType.VISIBLE_TEXT,
                content=chunk,
                source_url=source_url,
            )
            if item:
                items.append(item)

    for link in wr.relevant_internal_links:
        # Content uses actual URL; label_hint is not fabricated into content.
        item = _registry_item(
            item_id="page:internal_link:__tmp__",
            origin=EvidenceOrigin.PAGE_FIELD,
            evidence_type=EvidenceType.INTERNAL_LINK,
            content=link.url,
            source_url=link.url,
        )
        if item:
            items.append(item)

    return items


def _iter_signal_items(
    qualification_input: QualificationInput,
    *,
    signal_evidence: dict[str, list[dict[str, Any]]] | None = None,
) -> list[EvidenceRegistryItem]:
    """Build signal evidence registry items with stable placeholder IDs.

    Final sequential IDs are assigned after deduplication.
    """
    if not signal_evidence:
        return []

    allowed_keys = [sig.signal_key for sig in qualification_input.deterministic_signals]
    allowed_key_set = set(allowed_keys)
    unknown_keys = sorted(set(signal_evidence.keys()) - allowed_key_set)
    if unknown_keys:
        raise EvidenceRegistryError(
            "Signal evidence contains unknown/untrusted signal keys not present in input: "
            + ", ".join(unknown_keys)
        )

    items: list[EvidenceRegistryItem] = []
    inspected_host = None
    inspected = _safe_source_url(
        qualification_input.research_context.final_url,
        qualification_input.research_context.inspected_url,
    )
    if inspected:
        try:
            inspected_host = (urlsplit(inspected).hostname or "").lower() or None
        except ValueError:
            inspected_host = None

    # Deterministic order: follow deterministic_signals order.
    ordered_keys: list[str] = []
    seen_keys: set[str] = set()
    for sig in qualification_input.deterministic_signals:
        if sig.signal_key in seen_keys:
            continue
        ordered_keys.append(sig.signal_key)
        seen_keys.add(sig.signal_key)

    for signal_key in ordered_keys:
        raw_items = signal_evidence.get(signal_key) or []
        if not isinstance(raw_items, list):
            raise EvidenceRegistryError(
                f"Signal evidence for '{signal_key}' must be a list of evidence mappings."
            )
        for idx, raw in enumerate(raw_items):
            if not isinstance(raw, dict):
                raise EvidenceRegistryError(
                    f"Signal evidence item must be a mapping for signal '{signal_key}' at index {idx}."
                )
            kind = str(raw.get("kind") or "").strip().lower() or None
            value = raw.get("value")
            source_url = raw.get("source_url")
            if value is None:
                continue
            content = _clean_text(str(value))
            if not content:
                continue
            ev_type = _signal_evidence_type(kind)
            # If kind is URL-like and host differs from inspected host, classify as external.
            if kind == "url" and _is_external_url(str(source_url) if source_url else str(value), inspected_host=inspected_host):
                ev_type = EvidenceType.EXTERNAL_LINK
            elif kind == "url":
                ev_type = EvidenceType.INTERNAL_LINK
            item = _registry_item(
                item_id=f"signal:{signal_key}:__tmp__",
                origin=EvidenceOrigin.DETERMINISTIC_SIGNAL,
                evidence_type=ev_type,
                content=content,
                source_url=str(source_url).strip() if isinstance(source_url, str) and source_url.strip() else None,
                signal_key=signal_key,
            )
            if item:
                items.append(item)
    return items


def _iter_research_items(qualification_input: QualificationInput) -> list[EvidenceRegistryItem]:
    """Build research-context evidence items with stable placeholder IDs.

    Final sequential IDs are assigned after deduplication.
    """
    items: list[EvidenceRegistryItem] = []
    rc = qualification_input.research_context
    source_url = _safe_source_url(rc.final_url, rc.inspected_url)

    status_item = _registry_item(
        item_id="research:status:__tmp__",
        origin=EvidenceOrigin.RESEARCH_CONTEXT,
        evidence_type=EvidenceType.RESEARCH_STATUS,
        content=rc.research_status.value,
        source_url=source_url,
    )
    if status_item:
        items.append(status_item)

    for limitation in rc.limitations:
        item = _registry_item(
            item_id="research:limitation:__tmp__",
            origin=EvidenceOrigin.RESEARCH_CONTEXT,
            evidence_type=EvidenceType.RESEARCH_LIMITATION,
            content=limitation,
            source_url=source_url,
        )
        if item:
            items.append(item)
    return items


def _origin_type_allowed(item: EvidenceRegistryItem) -> bool:
    if item.origin == EvidenceOrigin.PAGE_FIELD:
        return item.type in {
            EvidenceType.PAGE_TITLE,
            EvidenceType.META_DESCRIPTION,
            EvidenceType.HEADING,
            EvidenceType.VISIBLE_TEXT,
            EvidenceType.INTERNAL_LINK,
            EvidenceType.EXTERNAL_LINK,
        }
    if item.origin == EvidenceOrigin.DETERMINISTIC_SIGNAL:
        return item.type in {
            EvidenceType.SIGNAL_EVIDENCE,
            EvidenceType.INTERNAL_LINK,
            EvidenceType.EXTERNAL_LINK,
            EvidenceType.PAGE_TITLE,
            EvidenceType.META_DESCRIPTION,
            EvidenceType.HEADING,
            EvidenceType.VISIBLE_TEXT,
        }
    if item.origin == EvidenceOrigin.RESEARCH_CONTEXT:
        return item.type in {EvidenceType.RESEARCH_STATUS, EvidenceType.RESEARCH_LIMITATION}
    return False


def _page_field_name(item: EvidenceRegistryItem) -> str:
    mapping = {
        EvidenceType.PAGE_TITLE: "title",
        EvidenceType.META_DESCRIPTION: "meta_description",
        EvidenceType.HEADING: "heading",  # refined below
        EvidenceType.VISIBLE_TEXT: "visible_text",
        EvidenceType.INTERNAL_LINK: "internal_link",
        EvidenceType.EXTERNAL_LINK: "external_link",
    }
    name = mapping.get(item.type)
    if not name:
        raise EvidenceRegistryError(f"Unsupported page evidence type for ID assignment: {item.type}.")
    if item.type == EvidenceType.HEADING:
        # Heading field name is determined by the placeholder namespace during build; after
        # reassignment we preserve h1/h2 via existing prefix carried in a temporary attribute
        # is not possible, so builder uses dedicated namespaces via _id_namespace.
        raise EvidenceRegistryError("Heading evidence requires explicit namespace for ID assignment.")
    return name


def _id_namespace(item: EvidenceRegistryItem) -> tuple[str, ...]:
    """Namespace key for sequential ID assignment after deduplication."""
    if item.origin == EvidenceOrigin.RESEARCH_CONTEXT:
        if item.type == EvidenceType.RESEARCH_STATUS:
            return ("research", "status")
        if item.type == EvidenceType.RESEARCH_LIMITATION:
            return ("research", "limitation")
        raise EvidenceRegistryError(f"Unsupported research evidence type: {item.type}.")

    if item.origin == EvidenceOrigin.DETERMINISTIC_SIGNAL:
        if not item.signal_key:
            raise EvidenceRegistryError("Deterministic signal evidence requires signal_key for ID assignment.")
        return ("signal", item.signal_key)

    if item.origin == EvidenceOrigin.PAGE_FIELD:
        if item.type == EvidenceType.PAGE_TITLE:
            return ("page", "title")
        if item.type == EvidenceType.META_DESCRIPTION:
            return ("page", "meta_description")
        if item.type == EvidenceType.VISIBLE_TEXT:
            return ("page", "visible_text")
        if item.type == EvidenceType.INTERNAL_LINK:
            return ("page", "internal_link")
        if item.type == EvidenceType.EXTERNAL_LINK:
            return ("page", "external_link")
        if item.type == EvidenceType.HEADING:
            # Headings need h1/h2 distinction; builder stores this in _namespace_hint.
            hint = getattr(item, "_namespace_hint", None)
            if hint in {"h1", "h2"}:
                return ("page", hint)
            raise EvidenceRegistryError("Heading evidence missing h1/h2 namespace hint.")
        raise EvidenceRegistryError(f"Unsupported page evidence type: {item.type}.")

    raise EvidenceRegistryError(f"Unsupported evidence origin: {item.origin}.")


def _validate_item_integrity(item: EvidenceRegistryItem, *, index: int) -> None:
    if item.origin is None:
        raise EvidenceRegistryError(f"Evidence registry item at index {index} is missing origin.")
    if not _origin_type_allowed(item):
        raise EvidenceRegistryError(
            f"Evidence registry item '{item.id}' has invalid origin/type combination: "
            f"{item.origin.value}/{item.type.value}."
        )
    if not item.content or not item.content.strip():
        raise EvidenceRegistryError(f"Evidence registry item '{item.id}' has empty content.")
    if len(item.content) > MAX_EVIDENCE_CONTENT_CHARS:
        raise EvidenceRegistryError(f"Evidence registry item '{item.id}' exceeds content length limit.")

    # source_url nullability rules (contract 5.3)
    if item.origin == EvidenceOrigin.RESEARCH_CONTEXT:
        # MAY be null for research status/limitation
        pass
    elif item.origin in {EvidenceOrigin.PAGE_FIELD, EvidenceOrigin.DETERMINISTIC_SIGNAL}:
        # SHOULD be present; MAY be null only when unavailable. We cannot prove availability here,
        # so do not reject nulls, but enforce type/shape when present.
        pass

    if item.origin == EvidenceOrigin.DETERMINISTIC_SIGNAL and not item.signal_key:
        raise EvidenceRegistryError(f"Deterministic signal evidence '{item.id}' must include signal_key.")

    # Basic deterministic ID convention checks.
    parts = item.id.split(":")
    if len(parts) < 3:
        raise EvidenceRegistryError(f"Evidence registry item '{item.id}' has invalid ID format.")
    prefix = parts[0]
    if prefix == "page" and item.origin != EvidenceOrigin.PAGE_FIELD:
        raise EvidenceRegistryError(f"Evidence registry item '{item.id}' has mismatched ID prefix/origin.")
    if prefix == "signal" and item.origin != EvidenceOrigin.DETERMINISTIC_SIGNAL:
        raise EvidenceRegistryError(f"Evidence registry item '{item.id}' has mismatched ID prefix/origin.")
    if prefix == "research" and item.origin != EvidenceOrigin.RESEARCH_CONTEXT:
        raise EvidenceRegistryError(f"Evidence registry item '{item.id}' has mismatched ID prefix/origin.")
    if prefix not in {"page", "signal", "research"}:
        raise EvidenceRegistryError(f"Evidence registry item '{item.id}' has unsupported ID prefix.")
    # index segment must be integer
    try:
        int(parts[-1])
    except ValueError as exc:
        raise EvidenceRegistryError(f"Evidence registry item '{item.id}' must end with numeric index.") from exc


def build_evidence_registry(
    qualification_input: QualificationInput | dict[str, Any],
    *,
    signal_evidence: dict[str, list[dict[str, Any]]] | None = None,
) -> list[EvidenceRegistryItem]:
    """Build a deterministic Evidence Registry from validated qualification input.

    Internal pure-function boundary:
    - The caller MUST provide server-originated, trusted `signal_evidence` derived from
      persisted research signals (e.g. CompanyResearch.signals) for the same inspected
      research context. Do NOT pass arbitrary client-supplied evidence.
    - This function does not authenticate callers and performs no I/O; it only transforms
      already-validated input into registry items.

    Args:
        qualification_input: Validated QualificationInput (or dict parseable by it).
        signal_evidence: Optional mapping of signal_key -> list of evidence dicts in
            existing research signal shape ({kind, value, source_url}). Needed because
            QualificationInput stores signal evidence IDs, not raw payloads.

    Returns:
        Deterministically ordered, deduplicated, integrity-validated registry.

    Raises:
        EvidenceRegistryError: on invalid signal evidence shape, registry overflow, or
            integrity violations.
    """
    qinput = (
        qualification_input
        if isinstance(qualification_input, QualificationInput)
        else QualificationInput.model_validate(qualification_input)
    )

    # Deterministic source order by contract/source priority.
    items: list[EvidenceRegistryItem] = []
    items.extend(_iter_page_items(qinput))
    items.extend(_iter_signal_items(qinput, signal_evidence=signal_evidence))
    items.extend(_iter_research_items(qinput))

    # Stable dedup (preserve first occurrence). Contract key: (type, source_url, content).
    deduped: list[EvidenceRegistryItem] = []
    seen: set[tuple[str, str, str]] = set()
    for item in items:
        key = _dedup_key(item)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(item)

    # Reassign deterministic sequential IDs after deduplication (no gaps) per namespace.
    reassigned: list[EvidenceRegistryItem] = []
    counters: dict[tuple[str, ...], int] = {}
    for item in deduped:
        namespace = _id_namespace(item)
        index = counters.get(namespace, 0)
        new_id = _format_item_id(item, index)
        counters[namespace] = index + 1
        reassigned.append(item.model_copy(update={"id": new_id}))

    # Contract states max 120 items total (hard cap) and requires deterministic handling.
    # It does NOT define a priority-based truncation order for evidence items; silently
    # discarding evidence would be unsafe. Fail loudly so caller can reduce input.
    if len(reassigned) > MAX_EVIDENCE_REGISTRY_ITEMS:
        raise EvidenceRegistryError(
            f"Evidence registry exceeds max items ({MAX_EVIDENCE_REGISTRY_ITEMS}): {len(reassigned)}. "
            "Reduce server-prepared evidence before building the registry."
        )

    validate_evidence_registry(reassigned)
    return reassigned


def validate_evidence_registry(registry: list[EvidenceRegistryItem] | list[dict[str, Any]]) -> list[EvidenceRegistryItem]:
    """Validate evidence registry integrity and return normalized Pydantic items."""
    normalized: list[EvidenceRegistryItem] = []
    for i, item in enumerate(registry):
        try:
            normalized.append(item if isinstance(item, EvidenceRegistryItem) else EvidenceRegistryItem.model_validate(item))
        except Exception as exc:  # noqa: BLE001 - surface as domain error
            raise EvidenceRegistryError(f"Evidence registry item at index {i} is invalid: {exc}") from exc

    if len(normalized) > MAX_EVIDENCE_REGISTRY_ITEMS:
        raise EvidenceRegistryError(
            f"Evidence registry exceeds max items ({MAX_EVIDENCE_REGISTRY_ITEMS}): {len(normalized)}."
        )

    seen_ids: set[str] = set()
    for idx, item in enumerate(normalized):
        _validate_item_integrity(item, index=idx)
        if item.id in seen_ids:
            raise EvidenceRegistryError(f"Duplicate evidence registry ID: '{item.id}'.")
        seen_ids.add(item.id)

    return normalized


def resolve_evidence_ids(
    evidence_ids: list[str],
    registry: list[EvidenceRegistryItem] | list[dict[str, Any]],
) -> list[EvidenceRegistryItem]:
    """Resolve evidence IDs against a validated registry.

    - Preserves requested ID order.
    - Rejects unknown IDs.
    - Rejects duplicate registry IDs.
    - Returns structured EvidenceRegistryItem objects.
    """
    validated_registry = validate_evidence_registry(registry)
    by_id = {item.id: item for item in validated_registry}

    resolved: list[EvidenceRegistryItem] = []
    for evidence_id in evidence_ids:
        if not isinstance(evidence_id, str) or not evidence_id.strip():
            raise EvidenceRegistryError("Evidence ID must be a non-empty string.")
        item = by_id.get(evidence_id)
        if item is None:
            raise EvidenceRegistryError(f"Unknown evidence ID: '{evidence_id}'.")
        resolved.append(item)
    return resolved


def build_resolved_evidence_map(
    evidence_ids: list[str],
    registry: list[EvidenceRegistryItem] | list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Resolve IDs and return a mapping suitable for persistence/debugging."""
    resolved = resolve_evidence_ids(evidence_ids, registry)
    out: dict[str, dict[str, Any]] = {}
    for item in resolved:
        # Preserve first mapping for duplicate requested IDs (deterministic, explicit).
        if item.id not in out:
            out[item.id] = item.model_dump(mode="json")
    return out
