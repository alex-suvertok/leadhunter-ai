"""Tests for deterministic website-signal scoring (Phase 5.2.1)."""

from __future__ import annotations

import copy
from decimal import Decimal

import pytest

from apps.companies.models import Company, CompanyResearch
from integrations.qualification.exceptions import QualificationInputError
from integrations.qualification.scoring import (
    CONFIDENCE_MULTIPLIERS,
    DETERMINISTIC_SCORING_RUBRIC,
    MAX_TOTAL_SCORE,
    calculate_deterministic_score,
)


def _all_signal_keys() -> list[str]:
    keys: list[str] = []
    for cat in DETERMINISTIC_SCORING_RUBRIC.values():
        keys.extend(cat["signals"].keys())
    return keys


def _signal(
    key: str,
    *,
    status: str = "detected",
    confidence: str = "high",
    evidence: list[dict] | None = None,
) -> dict:
    if evidence is None and status == "detected":
        evidence = [{"kind": "text", "value": f"evidence for {key}", "source_url": "https://example.com"}]
    if evidence is None:
        evidence = []
    return {
        "key": key,
        "category": "test",
        "detected": status == "detected",
        "confidence": confidence,
        "status": status,
        "source_url": "https://example.com",
        "evidence": evidence,
    }


def _signals_payload(signals: list[dict]) -> dict:
    detected = sum(1 for s in signals if s.get("status") == "detected")
    not_detected = sum(1 for s in signals if s.get("status") == "not_detected")
    unknown = sum(1 for s in signals if s.get("status") == "unknown")
    return {
        "source_url": "https://example.com",
        "signals": signals,
        "metadata": {
            "total": len(signals),
            "detected": detected,
            "not_detected": not_detected,
            "unknown": unknown,
        },
    }


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(name="Score Co", domain="score.example", website="https://score.example")


def _research(company: Company, *, status: str = CompanyResearch.Status.SUCCESS, signals: dict | None = None) -> CompanyResearch:
    return CompanyResearch.objects.create(
        company=company,
        status=status,
        requested_url="https://score.example",
        final_url="https://score.example",
        page_data={"title": "Score Co"} if status == CompanyResearch.Status.SUCCESS else {},
        signals=signals if signals is not None else _signals_payload([]),
    )


def test_all_signals_detected_high_confidence_produce_100(company: Company) -> None:
    signals = [_signal(key, status="detected", confidence="high") for key in _all_signal_keys()]
    research = _research(company, signals=_signals_payload(signals))

    result = calculate_deterministic_score(research)

    assert result.score == 100
    assert result.max_score == 100
    assert result.detected_signal_count == len(_all_signal_keys())
    assert result.scored_signal_count == len(_all_signal_keys())
    assert sum(result.category_scores.values()) == 100
    # every configured signal contributes full points
    for cat in DETERMINISTIC_SCORING_RUBRIC.values():
        for key, points in cat["signals"].items():
            assert result.signal_scores[key] == float(points)


def test_no_detected_signals_produce_zero(company: Company) -> None:
    signals = [_signal(key, status="not_detected", confidence="none") for key in _all_signal_keys()]
    research = _research(company, signals=_signals_payload(signals))

    result = calculate_deterministic_score(research)

    assert result.score == 0
    assert result.detected_signal_count == 0
    assert result.scored_signal_count == 0
    assert all(v == 0 for v in result.signal_scores.values())


def test_missing_signals_produce_zero_for_missing_only(company: Company) -> None:
    # Only one detected signal present; others missing.
    signals = [_signal("ecom_product_catalog", status="detected", confidence="high")]
    research = _research(company, signals=_signals_payload(signals))

    result = calculate_deterministic_score(research)

    assert result.signal_scores["ecom_product_catalog"] == 10.0
    assert result.signal_scores["ecom_cart"] == 0.0
    assert result.score == 10
    assert result.detected_signal_count == 1
    assert result.scored_signal_count == 1


def test_not_detected_and_unknown_produce_zero(company: Company) -> None:
    signals = [
        _signal("ecom_product_catalog", status="not_detected", confidence="none"),
        _signal("ecom_cart", status="unknown", confidence="low"),
    ]
    research = _research(company, signals=_signals_payload(signals))

    result = calculate_deterministic_score(research)

    assert result.score == 0
    assert result.signal_scores["ecom_product_catalog"] == 0.0
    assert result.signal_scores["ecom_cart"] == 0.0
    assert result.detected_signal_count == 0


@pytest.mark.parametrize(
    ("confidence", "expected"),
    [("high", 10.0), ("medium", 7.5), ("low", 5.0)],
)
def test_confidence_multipliers_applied(company: Company, confidence: str, expected: float) -> None:
    signals = [_signal("ecom_product_catalog", status="detected", confidence=confidence)]
    research = _research(company, signals=_signals_payload(signals))

    result = calculate_deterministic_score(research)

    assert result.signal_scores["ecom_product_catalog"] == expected
    assert result.score == round(expected)  # ROUND_HALF_UP
    assert CONFIDENCE_MULTIPLIERS[confidence] in {1.0, 0.75, 0.5}


def test_detected_signal_without_evidence_is_rejected(company: Company) -> None:
    signals = [_signal("ecom_product_catalog", status="detected", confidence="high", evidence=[])]
    research = _research(company, signals=_signals_payload(signals))

    with pytest.raises(QualificationInputError, match="detected signal has no valid evidence"):
        calculate_deterministic_score(research)


def test_detected_signal_with_blank_evidence_value_is_rejected(company: Company) -> None:
    signals = [
        _signal(
            "ecom_product_catalog",
            status="detected",
            confidence="high",
            evidence=[{"kind": "text", "value": "   ", "source_url": "https://example.com"}],
        )
    ]
    research = _research(company, signals=_signals_payload(signals))

    with pytest.raises(QualificationInputError, match="detected signal has no valid evidence"):
        calculate_deterministic_score(research)


def test_none_confidence_contributes_zero_points(company: Company) -> None:
    signals = [_signal("ecom_product_catalog", status="detected", confidence="none")]
    research = _research(company, signals=_signals_payload(signals))

    result = calculate_deterministic_score(research)

    assert result.signal_scores["ecom_product_catalog"] == 0.0
    assert result.score == 0
    assert result.detected_signal_count == 1
    assert result.scored_signal_count == 0


@pytest.mark.parametrize("confidence", ["invalid", "", "NONE", "medium "])
def test_invalid_or_missing_like_confidence_contributes_zero(company: Company, confidence: str) -> None:
    # Invalid/unknown confidence values are handled explicitly as no-confidence (0 points).
    signals = [_signal("ecom_product_catalog", status="detected", confidence="high")]
    payload = _signals_payload(signals)
    payload["signals"][0]["confidence"] = confidence
    research = _research(company, signals=payload)

    result = calculate_deterministic_score(research)

    assert result.signal_scores["ecom_product_catalog"] == 0.0
    assert result.score == 0
    assert result.detected_signal_count == 1
    assert result.scored_signal_count == 0


def test_missing_confidence_contributes_zero(company: Company) -> None:
    payload = _signals_payload([_signal("ecom_product_catalog", status="detected", confidence="high")])
    del payload["signals"][0]["confidence"]
    research = _research(company, signals=payload)

    result = calculate_deterministic_score(research)
    assert result.signal_scores["ecom_product_catalog"] == 0.0
    assert result.score == 0
    assert result.scored_signal_count == 0


def test_category_caps_and_total_respected(company: Company) -> None:
    # Max points per category should not exceed configured max even with all signals.
    signals = [_signal(key, status="detected", confidence="high") for key in _all_signal_keys()]
    research = _research(company, signals=_signals_payload(signals))
    result = calculate_deterministic_score(research)

    for name, cat in DETERMINISTIC_SCORING_RUBRIC.items():
        assert result.category_scores[name] == cat["max_points"]
    assert result.score <= MAX_TOTAL_SCORE
    assert result.max_score == MAX_TOTAL_SCORE


def test_result_breakdown_is_correct(company: Company) -> None:
    signals = [
        _signal("ecom_product_catalog", status="detected", confidence="high"),   # 10
        _signal("ecom_cart", status="detected", confidence="medium"),            # 3.75
        _signal("payments_online", status="detected", confidence="low"),         # 3.0
        _signal("support_phone", status="not_detected", confidence="none"),      # 0
    ]
    research = _research(company, signals=_signals_payload(signals))
    result = calculate_deterministic_score(research)

    assert result.category_scores["ecommerce_foundation"] == 14  # 10 + 3.75 rounded
    assert result.signal_scores["ecom_product_catalog"] == 10.0
    assert result.signal_scores["ecom_cart"] == 3.75
    assert result.signal_scores["payments_online"] == 3.0
    assert result.signal_scores["support_phone"] == 0.0
    assert result.score == 17  # 16.75 -> 17 (ROUND_HALF_UP)
    assert result.detected_signal_count == 3
    assert result.scored_signal_count == 3


def test_evidence_count_is_correct(company: Company) -> None:
    signals = [
        _signal(
            "ecom_product_catalog",
            status="detected",
            confidence="high",
            evidence=[
                {"kind": "text", "value": "one", "source_url": "https://example.com"},
                {"kind": "url", "value": "https://example.com/catalog", "source_url": "https://example.com"},
                {"kind": "text", "value": "   ", "source_url": "https://example.com"},  # invalid/blank not counted
            ],
        ),
        _signal("delivery_general", status="detected", confidence="medium", evidence=[{"kind": "text", "value": "delivery", "source_url": "https://example.com"}]),
        _signal("support_phone", status="not_detected", confidence="none", evidence=[]),
    ]
    research = _research(company, signals=_signals_payload(signals))
    result = calculate_deterministic_score(research)

    assert result.evidence_count == 3
    assert result.detected_signal_count == 2


@pytest.mark.parametrize("status", ["failed", "blocked", "unsupported"])
def test_non_success_research_returns_insufficient_evidence_result(company: Company, status: str) -> None:
    research = _research(company, status=status, signals=_signals_payload([]))
    result = calculate_deterministic_score(research)

    assert result.score == 0
    assert result.max_score == 100
    assert result.detected_signal_count == 0
    assert result.scored_signal_count == 0
    assert result.evidence_count == 0
    assert "insufficient website research evidence" in result.explanation.lower()
    assert f"research_status={status}" in result.explanation
    assert "poor-lead" in result.explanation.lower()


def test_malformed_signals_structure_rejected(company: Company) -> None:
    research = _research(company, signals={"signals": "oops"})  # type: ignore[dict-item]
    with pytest.raises(QualificationInputError, match="company_research.signals.signals"):
        calculate_deterministic_score(research)


def test_malformed_signal_item_rejected(company: Company) -> None:
    research = _research(company, signals={"signals": ["bad"]})  # type: ignore[list-item]
    with pytest.raises(QualificationInputError, match="must be an object/dict"):
        calculate_deterministic_score(research)


def test_duplicate_signal_key_rejected(company: Company) -> None:
    payload = _signals_payload([
        _signal("ecom_product_catalog", status="detected", confidence="high"),
        _signal("ecom_product_catalog", status="detected", confidence="high"),
    ])
    research = _research(company, signals=payload)
    with pytest.raises(QualificationInputError, match="duplicate signal key"):
        calculate_deterministic_score(research)


def test_deterministic_repeated_calculation(company: Company) -> None:
    signals = [_signal("ecom_product_catalog", status="detected", confidence="medium"), _signal("payments_online", status="detected", confidence="low")]
    research = _research(company, signals=_signals_payload(signals))

    r1 = calculate_deterministic_score(research)
    r2 = calculate_deterministic_score(research)

    assert r1 == r2
    assert r1.to_dict() == r2.to_dict()


def test_original_research_json_not_mutated(company: Company) -> None:
    payload = _signals_payload([_signal("ecom_product_catalog", status="detected", confidence="high")])
    research = _research(company, signals=payload)
    before = copy.deepcopy(research.signals)

    calculate_deterministic_score(research)

    research.refresh_from_db()
    assert research.signals == before


def test_requires_explicit_company_research_instance() -> None:
    with pytest.raises(QualificationInputError, match="CompanyResearch instance"):
        calculate_deterministic_score({"signals": {}})  # type: ignore[arg-type]


def test_no_external_calls(monkeypatch, company: Company) -> None:
    # Guard against accidental HTTP usage.
    import socket

    def blocked(*args, **kwargs):
        raise AssertionError("Network access is not allowed in deterministic scoring")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)

    research = _research(company, signals=_signals_payload([_signal("ecom_product_catalog", status="detected", confidence="high")]))
    result = calculate_deterministic_score(research)
    assert result.score == 10


def test_explanation_mentions_observable_signals_not_internal_inefficiency(company: Company) -> None:
    research = _research(company, signals=_signals_payload([_signal("ecom_product_catalog", status="detected", confidence="high")]))
    result = calculate_deterministic_score(research)
    text = result.explanation.lower()
    assert "observable" in text
    assert "operational footprint" in text
    assert "manual" not in text
    assert "inefficien" not in text
