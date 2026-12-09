"""Deterministic website-signal scoring (Phase 5.2.1 MVP).

Pure, transparent scoring from persisted CompanyResearch signals only.
No DB writes, no HTTP, no LLM.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Mapping

from apps.companies.models import CompanyResearch
from integrations.qualification.exceptions import QualificationInputError

# ---------------------------------------------------------------------------
# Rubric (centralized). Initial MVP weights, not statistically calibrated.
# ---------------------------------------------------------------------------

MAX_TOTAL_SCORE = 100

# Category -> (max_points, ordered signal keys with point weights)
DETERMINISTIC_SCORING_RUBRIC: dict[str, dict[str, Any]] = {
    "ecommerce_foundation": {
        "label": "E-commerce foundation",
        "max_points": 30,
        "signals": {
            "ecom_product_catalog": 10,
            "ecom_category_links": 5,
            "ecom_product_pages": 5,
            "ecom_prices": 5,
            "ecom_cart": 5,
        },
    },
    "checkout_and_payments": {
        "label": "Checkout and payments",
        "max_points": 20,
        "signals": {
            "ecom_checkout": 8,
            "payments_online": 6,
            "payments_processors": 3,
            "payments_cod": 2,
            "payments_bank_transfer": 1,
        },
    },
    "delivery_and_fulfillment": {
        "label": "Delivery and fulfillment",
        "max_points": 15,
        "signals": {
            "delivery_general": 4,
            "delivery_carriers": 5,
            "delivery_pickup": 2,
            "delivery_returns": 2,
            "ops_order_tracking": 2,
        },
    },
    "customer_operations": {
        "label": "Customer operations",
        "max_points": 15,
        "signals": {
            "support_phone": 2,
            "support_email": 2,
            "support_contact_form": 3,
            "support_faq": 2,
            "support_messenger_telegram": 2,
            "support_messenger_viber": 1,
            "support_live_chat": 3,
        },
    },
    "operational_maturity_and_integrations": {
        "label": "Operational maturity and integrations",
        "max_points": 20,
        "signals": {
            "ops_account": 2,
            "ops_registration": 2,
            "ops_loyalty_program": 2,
            "ops_b2b_wholesale": 3,
            "integrations_crm": 4,
            "integrations_erp": 4,
            "integrations_marketing_analytics": 3,
        },
    },
}

# Confidence multipliers (deterministic). Missing/none/invalid => 0.0.
CONFIDENCE_MULTIPLIERS: dict[str, float] = {
    "high": 1.0,
    "medium": 0.75,
    "low": 0.5,
    "none": 0.0,
}

_ALLOWED_STATUSES = {"detected", "not_detected", "unknown"}
_ALLOWED_CONFIDENCES = set(CONFIDENCE_MULTIPLIERS.keys())


@dataclass(frozen=True, slots=True)
class DeterministicScoreResult:
    """Transparent deterministic scoring result (JSON-serializable via to_dict)."""

    score: int
    max_score: int
    category_scores: dict[str, int]
    signal_scores: dict[str, float]
    detected_signal_count: int
    scored_signal_count: int
    evidence_count: int
    explanation: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": self.score,
            "max_score": self.max_score,
            "category_scores": dict(self.category_scores),
            "signal_scores": dict(self.signal_scores),
            "detected_signal_count": self.detected_signal_count,
            "scored_signal_count": self.scored_signal_count,
            "evidence_count": self.evidence_count,
            "explanation": self.explanation,
        }


def _err(field: str, message: str) -> QualificationInputError:
    return QualificationInputError(f"{field}: {message}")


def _validate_company_research(company_research: Any) -> CompanyResearch:
    if not isinstance(company_research, CompanyResearch):
        raise _err("company_research", "must be a CompanyResearch instance")
    if company_research.id is None:
        raise _err("company_research.id", "must be present")
    if not isinstance(company_research.status, str) or not company_research.status.strip():
        raise _err("company_research.status", "must be a non-empty string")
    return company_research


def _extract_signal_items(company_research: CompanyResearch) -> list[dict[str, Any]]:
    raw_signals = company_research.signals
    if raw_signals is None:
        raw_signals = {}
    if not isinstance(raw_signals, Mapping):
        raise _err("company_research.signals", "must be an object/dict")

    items = raw_signals.get("signals", [])
    if items is None:
        items = []
    if not isinstance(items, list):
        raise _err("company_research.signals.signals", "must be a list")

    normalized: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for idx, raw in enumerate(items):
        field = f"company_research.signals.signals[{idx}]"
        if not isinstance(raw, Mapping):
            raise _err(field, "must be an object/dict")

        key = raw.get("key")
        status = raw.get("status")
        confidence = raw.get("confidence")
        evidence = raw.get("evidence", [])

        if not isinstance(key, str) or not key.strip():
            raise _err(f"{field}.key", "must be a non-empty string")
        key = key.strip()
        if key in seen_keys:
            raise _err(f"{field}.key", f"duplicate signal key '{key}'")
        seen_keys.add(key)

        if not isinstance(status, str) or status not in _ALLOWED_STATUSES:
            raise _err(f"{field}.status", "must be one of: detected, not_detected, unknown")

        # Missing/invalid confidence => contributes zero points (explicit rule).
        if confidence is None or not isinstance(confidence, str) or confidence not in _ALLOWED_CONFIDENCES:
            confidence = "none"
        confidence = confidence.strip().lower()

        if evidence is None:
            evidence = []
        if not isinstance(evidence, list):
            raise _err(f"{field}.evidence", "must be a list")

        valid_evidence_count = 0
        for eidx, ev in enumerate(evidence):
            ev_field = f"{field}.evidence[{eidx}]"
            if not isinstance(ev, Mapping):
                raise _err(ev_field, "must be an object/dict")
            value = ev.get("value")
            # kind/source_url may be present; value is required for evidence to be meaningful.
            if value is None:
                continue
            if not isinstance(value, str):
                raise _err(f"{ev_field}.value", "must be a string when present")
            if value.strip():
                valid_evidence_count += 1

        # Do not silently ignore malformed detected evidence.
        if status == "detected" and valid_evidence_count == 0:
            # Explicit: detected signal must have valid evidence to contribute / be considered valid.
            # We keep this as a hard validation error because "silently ignore malformed detected evidence" is forbidden.
            raise _err(field, "detected signal has no valid evidence items")

        normalized.append(
            {
                "key": key,
                "status": status,
                "confidence": confidence,
                "valid_evidence_count": valid_evidence_count,
            }
        )

    return normalized


def _round_score(value: Decimal) -> int:
    """Deterministic rounding: nearest integer, halves round up (ROUND_HALF_UP)."""
    rounded = int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    return max(0, min(MAX_TOTAL_SCORE, rounded))


def _build_explanation(
    *,
    score: int,
    max_score: int,
    category_scores: dict[str, int],
    detected_signal_count: int,
    scored_signal_count: int,
    evidence_count: int,
    insufficient: bool,
    research_status: str,
) -> str:
    if insufficient:
        return (
            f"Deterministic score {score}/{max_score}: insufficient website research evidence "
            f"(research_status={research_status}). This is not a poor-lead assessment."
        )

    # Top categories by contribution (deterministic by score desc, then key).
    ranked = sorted(category_scores.items(), key=lambda kv: (-kv[1], kv[0]))
    top = [name for name, pts in ranked if pts > 0][:3]
    top_text = ", ".join(top) if top else "no scored categories"
    return (
        f"Deterministic score {score}/{max_score} from observable website signals. "
        f"Detected signals: {detected_signal_count}; scored signals (detected with valid evidence/confidence): {scored_signal_count}; "
        f"supporting evidence items: {evidence_count}. "
        f"Top contributing categories: {top_text}. "
        "Score reflects observable digital commerce/operational footprint only."
    )


def calculate_deterministic_score(company_research: CompanyResearch) -> DeterministicScoreResult:
    """Calculate transparent deterministic score from one explicit CompanyResearch record.

    Rules:
    - Uses only persisted signals from the supplied research record.
    - No latest-record selection, no DB writes, no HTTP, no LLM.
    - Non-success research returns zero/insufficient-evidence result (not poor lead).
    - Missing/unknown/not_detected/invalid confidence/no-valid-evidence => 0 points for that signal.
    - Rounding: ROUND_HALF_UP to nearest integer.
    """
    research = _validate_company_research(company_research)

    category_scores: dict[str, int] = {name: 0 for name in DETERMINISTIC_SCORING_RUBRIC}
    signal_scores: dict[str, float] = {}
    for cat in DETERMINISTIC_SCORING_RUBRIC.values():
        for signal_key in cat["signals"]:
            signal_scores[signal_key] = 0.0

    if research.status != "success":
        return DeterministicScoreResult(
            score=0,
            max_score=MAX_TOTAL_SCORE,
            category_scores=category_scores,
            signal_scores=signal_scores,
            detected_signal_count=0,
            scored_signal_count=0,
            evidence_count=0,
            explanation=_build_explanation(
                score=0,
                max_score=MAX_TOTAL_SCORE,
                category_scores=category_scores,
                detected_signal_count=0,
                scored_signal_count=0,
                evidence_count=0,
                insufficient=True,
                research_status=research.status,
            ),
        )

    signal_items = _extract_signal_items(research)
    by_key = {item["key"]: item for item in signal_items}

    detected_signal_count = 0
    scored_signal_count = 0
    evidence_count = 0
    total = Decimal("0")
    raw_category_totals: dict[str, Decimal] = {}

    for category_name, category in DETERMINISTIC_SCORING_RUBRIC.items():
        category_total = Decimal("0")
        for signal_key, configured_points in category["signals"].items():
            item = by_key.get(signal_key)
            if item is None:
                signal_scores[signal_key] = 0.0
                continue

            status = item["status"]
            confidence = item["confidence"]
            valid_evidence = int(item["valid_evidence_count"])

            if status == "detected":
                detected_signal_count += 1
                evidence_count += valid_evidence

            multiplier = CONFIDENCE_MULTIPLIERS.get(confidence, 0.0)
            contribution_dec = Decimal("0")
            # Only detected can contribute. Detected without valid evidence was rejected above.
            if status == "detected" and multiplier > 0.0 and valid_evidence > 0:
                contribution_dec = Decimal(str(configured_points)) * Decimal(str(multiplier))
                scored_signal_count += 1
                category_total += contribution_dec
                total += contribution_dec

            # Store exact decimal contribution as float for JSON-friendly DTO.
            signal_scores[signal_key] = float(contribution_dec)

        raw_category_totals[category_name] = category_total

    # Sum contributions, then round final result once (deterministic ROUND_HALF_UP).
    score = _round_score(total)
    # Category scores are rounded per category for readability; total is authoritative.
    for category_name, category_total in raw_category_totals.items():
        category_scores[category_name] = int(category_total.quantize(Decimal("1"), rounding=ROUND_HALF_UP))

    return DeterministicScoreResult(
        score=score,
        max_score=MAX_TOTAL_SCORE,
        category_scores=category_scores,
        signal_scores=signal_scores,
        detected_signal_count=detected_signal_count,
        scored_signal_count=scored_signal_count,
        evidence_count=evidence_count,
        explanation=_build_explanation(
            score=score,
            max_score=MAX_TOTAL_SCORE,
            category_scores=category_scores,
            detected_signal_count=detected_signal_count,
            scored_signal_count=scored_signal_count,
            evidence_count=evidence_count,
            insufficient=False,
            research_status=research.status,
        ),
    )
