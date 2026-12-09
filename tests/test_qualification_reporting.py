"""Tests for read-only qualification diagnostic report serializer."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal

from integrations.qualification.reporting import build_qualification_run_report
from integrations.qualification.service import QualificationAnalysisPayload


def _sample_payload(**overrides) -> QualificationAnalysisPayload:
    base = dict(
        lead_id=1,
        company_id=2,
        company_research_id=3,
        ai_score=74,
        confidence=Decimal("0.68"),
        reason="Reasoning summary (not included in report).",
        opportunities=[
            {"title": "Opp 1", "category": "order_processing"},
            {"title": "Opp 2", "category": "crm_integrations"},
        ],
        evidence={
            "company_research_id": 3,
            "source": {"company_research_id": 3, "company_id": 2, "lead_id": 1},
            "resolved_evidence": {"page:title:1": ["a", "b"], "signal:1": ["c"]},
            "evidence_registry": [{"id": "page:title:1"}, {"id": "signal:1"}, {"id": "research:status:1"}],
            "manual_review": {"required": False, "reasons": []},
            "warnings": ["minor warning in evidence envelope"],
        },
        manual_review_required=False,
        manual_review_reasons=[],
        warnings=["top-level warning"],
        provider="gemini",
        model="gemini-3.5-flash-lite",
        prompt_version="qualification-gemini-v1",
    )
    base.update(overrides)
    return QualificationAnalysisPayload(**base)


def test_build_qualification_run_report_maps_actual_dto_fields() -> None:
    payload = _sample_payload()

    report = build_qualification_run_report(payload, duration_seconds=3.21)

    assert report["company_id"] == 2
    assert report["company_research_id"] == 3
    assert report["lead_id"] == 1
    assert report["provider"] == "gemini"
    assert report["model"] == "gemini-3.5-flash-lite"
    assert report["prompt_version"] == "qualification-gemini-v1"
    assert report["ai_score"] == 74
    assert report["confidence"] == 0.68
    assert report["opportunities_count"] == 2
    assert report["business_type"] == "not_available"
    assert report["manual_review_required"] is False
    assert report["warnings"] == ["top-level warning"]
    assert report["duration_seconds"] == 3.21
    assert report["success"] is True
    assert report["error"] is None
    # Must not expose raw evidence payload or non-existent DTO field.
    assert "output" not in report
    assert "evidence" not in report


def test_build_qualification_run_report_evidence_summary_is_sanitized() -> None:
    payload = _sample_payload()

    report = build_qualification_run_report(payload)

    assert report["evidence_summary"] == {
        "company_research_id": 3,
        "evidence_registry_count": 3,
        "resolved_evidence_count": 2,
        "resolved_fields_count": 3,
        "manual_review_reasons_count": 0,
        "source_keys": ["company_id", "company_research_id", "lead_id"],
    }


def test_build_qualification_run_report_handles_optional_nulls() -> None:
    payload = _sample_payload(
        provider=None,
        model=None,
        prompt_version=None,
        manual_review_reasons=[],
        warnings=[],
        opportunities=[],
        evidence={},
    )

    report = build_qualification_run_report(payload, duration_seconds=None)

    assert report["provider"] is None
    assert report["model"] is None
    assert report["prompt_version"] is None
    assert report["opportunities_count"] == 0
    assert report["warnings"] == []
    assert report["duration_seconds"] is None
    assert report["evidence_summary"] == {
        "company_research_id": None,
        "evidence_registry_count": None,
        "resolved_evidence_count": None,
        "resolved_fields_count": None,
        "manual_review_reasons_count": None,
        "source_keys": None,
    }


def test_build_qualification_run_report_is_json_serializable_and_handles_decimal() -> None:
    payload = _sample_payload(confidence=Decimal("0.10"))

    report = build_qualification_run_report(payload, duration_seconds=1.5)
    dumped = json.dumps(report, ensure_ascii=False)

    assert '"confidence": 0.1' in dumped
    json.loads(dumped)


def test_build_qualification_run_report_does_not_access_nonexistent_output() -> None:
    @dataclass
    class PayloadWithoutOutput:
        lead_id: int = 1
        company_id: int = 2
        company_research_id: int = 3
        ai_score: int = 50
        confidence: Decimal = Decimal("0.5")
        reason: str = "r"
        opportunities: list = None
        evidence: dict = None
        manual_review_required: bool = False
        manual_review_reasons: list = None
        warnings: list = None
        provider: str | None = "gemini"
        model: str | None = "gemini-3.5-flash-lite"
        prompt_version: str | None = "qualification-gemini-v1"

        def __getattr__(self, name):
            if name == "output":
                raise AssertionError("report must not access payload.output")
            raise AttributeError(name)

    payload = PayloadWithoutOutput(opportunities=[], evidence={}, manual_review_reasons=[], warnings=[])

    report = build_qualification_run_report(payload)  # should not raise

    assert report["success"] is True
    assert report["opportunities_count"] == 0
