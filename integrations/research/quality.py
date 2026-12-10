"""Deterministic website-research quality evaluation (shared by audit + qualification).

Rules (preserved exactly from the Phase 6.1 research audit):
- ``insufficient_data``: visible_text length < 200 OR zero detected signals.
- ``ready``: visible_text length >= 500 AND >= 3 detected signals AND title present.
- ``needs_review``: everything else.
Read-only: operates on a CompanyResearch record's stored JSON only.
"""

from __future__ import annotations

from dataclasses import dataclass

MIN_TEXT_LENGTH_INSUFFICIENT = 200
MIN_TEXT_LENGTH_READY = 500
MIN_DETECTED_SIGNALS_READY = 3

READINESS_READY = "ready"
READINESS_NEEDS_REVIEW = "needs_review"
READINESS_INSUFFICIENT = "insufficient_data"


@dataclass(frozen=True, slots=True)
class ResearchQualityResult:
    readiness: str
    reasons: tuple[str, ...]
    text_length: int
    signals_extracted: int
    signals_detected: int
    has_title: bool


def _signal_items(signals: object) -> list[dict]:
    if not isinstance(signals, dict):
        return []
    items = signals.get("signals")
    if not isinstance(items, list):
        return []
    return [i for i in items if isinstance(i, dict)]


def _is_detected(item: dict) -> bool:
    return bool(item.get("detected")) or item.get("status") == "detected"


def evaluate_research_quality(record) -> ResearchQualityResult:
    """Classify one CompanyResearch record's stored data. Missing/malformed -> safe zeros."""
    page_data = getattr(record, "page_data", None)
    if not isinstance(page_data, dict):
        page_data = {}
    text = page_data.get("visible_text")
    text_length = len(text) if isinstance(text, str) else 0
    title = page_data.get("title")
    has_title = bool(title.strip()) if isinstance(title, str) else False

    items = _signal_items(getattr(record, "signals", None))
    detected = sum(1 for i in items if _is_detected(i))

    reasons: list[str] = []
    if text_length < MIN_TEXT_LENGTH_INSUFFICIENT:
        reasons.append(f"visible_text_length {text_length} < {MIN_TEXT_LENGTH_INSUFFICIENT}")
    if detected == 0:
        reasons.append("0 detected signals")

    if reasons:
        return ResearchQualityResult(
            readiness=READINESS_INSUFFICIENT,
            reasons=tuple(reasons),
            text_length=text_length,
            signals_extracted=len(items),
            signals_detected=detected,
            has_title=has_title,
        )

    unmet: list[str] = []
    if text_length < MIN_TEXT_LENGTH_READY:
        unmet.append(f"visible_text_length {text_length} < {MIN_TEXT_LENGTH_READY}")
    if detected < MIN_DETECTED_SIGNALS_READY:
        unmet.append(f"detected_signals {detected} < {MIN_DETECTED_SIGNALS_READY}")
    if not has_title:
        unmet.append("missing page title")

    if unmet:
        return ResearchQualityResult(
            readiness=READINESS_NEEDS_REVIEW,
            reasons=tuple(unmet),
            text_length=text_length,
            signals_extracted=len(items),
            signals_detected=detected,
            has_title=has_title,
        )

    return ResearchQualityResult(
        readiness=READINESS_READY,
        reasons=("sufficient text, title and detected signals",),
        text_length=text_length,
        signals_extracted=len(items),
        signals_detected=detected,
        has_title=has_title,
    )
