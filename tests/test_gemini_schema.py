"""Tests for Gemini-compatible JSON Schema projection (Phase 5.3.3)."""

from __future__ import annotations

import copy
import json

import pytest
from pydantic import ValidationError

from integrations.qualification.gemini_schema import build_gemini_response_json_schema
from integrations.qualification.schemas import QualificationOutput


REMOVED_KEYS = {
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "minItems",
    "maxItems",
    "title",
    "description",
}


def _walk_collect_keys(node, found: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            found.add(key)
            _walk_collect_keys(value, found)
    elif isinstance(node, list):
        for item in node:
            _walk_collect_keys(item, found)


def _walk_find_removed(node, path: str = "$", *, inside_properties_map: bool = False) -> list[str]:
    hits: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            child = f"{path}.{key}"
            # `properties` is a map of field-name -> schema. Field names may legitimately be
            # "title"/"description" and must be preserved; they are not schema metadata keys.
            if key == "properties" and isinstance(value, dict):
                for prop_name, prop_schema in value.items():
                    prop_path = f"{child}.{prop_name}"
                    hits.extend(_walk_find_removed(prop_schema, prop_path, inside_properties_map=False))
                continue
            if key in REMOVED_KEYS:
                hits.append(child)
            hits.extend(_walk_find_removed(value, child, inside_properties_map=False))
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            hits.extend(_walk_find_removed(item, f"{path}[{idx}]", inside_properties_map=False))
    return hits


def _collect_property_maps(node, path: str = "$", acc: dict[str, set[str]] | None = None) -> dict[str, set[str]]:
    if acc is None:
        acc = {}
    if isinstance(node, dict):
        props = node.get("properties")
        if isinstance(props, dict):
            acc[path] = set(props.keys())
        for key, value in node.items():
            _collect_property_maps(value, f"{path}.{key}", acc)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _collect_property_maps(item, f"{path}[{idx}]", acc)
    return acc


def _collect_required_maps(node, path: str = "$", acc: dict[str, list[str]] | None = None) -> dict[str, list[str]]:
    if acc is None:
        acc = {}
    if isinstance(node, dict):
        req = node.get("required")
        if isinstance(req, list):
            acc[path] = list(req)
        for key, value in node.items():
            _collect_required_maps(value, f"{path}.{key}", acc)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _collect_required_maps(item, f"{path}[{idx}]", acc)
    return acc


def _collect_enum_maps(node, path: str = "$", acc: dict[str, list] | None = None) -> dict[str, list]:
    if acc is None:
        acc = {}
    if isinstance(node, dict):
        if "enum" in node:
            acc[path] = list(node["enum"])
        for key, value in node.items():
            _collect_enum_maps(value, f"{path}.{key}", acc)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _collect_enum_maps(item, f"{path}[{idx}]", acc)
    return acc


def _collect_const_maps(node, path: str = "$", acc: dict[str, object] | None = None) -> dict[str, object]:
    if acc is None:
        acc = {}
    if isinstance(node, dict):
        if "const" in node:
            acc[path] = node["const"]
        for key, value in node.items():
            _collect_const_maps(value, f"{path}.{key}", acc)
    elif isinstance(node, list):
        for idx, item in enumerate(node):
            _collect_const_maps(item, f"{path}[{idx}]", acc)
    return acc


def _collect_values_for_key(node, key_name: str, acc: list | None = None) -> list:
    if acc is None:
        acc = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == key_name:
                acc.append(copy.deepcopy(value))
            _collect_values_for_key(value, key_name, acc)
    elif isinstance(node, list):
        for item in node:
            _collect_values_for_key(item, key_name, acc)
    return acc


def test_gemini_schema_projection_does_not_mutate_original_schema() -> None:
    original = QualificationOutput.model_json_schema()
    before = copy.deepcopy(original)

    projected = build_gemini_response_json_schema()

    assert projected is not original
    assert QualificationOutput.model_json_schema() == before
    # Original still has constraints (sanity guard for this test's purpose).
    original_keys: set[str] = set()
    _walk_collect_keys(original, original_keys)
    assert "minLength" in original_keys
    assert "maxItems" in original_keys


def test_gemini_schema_has_no_removed_constraint_keys() -> None:
    projected = build_gemini_response_json_schema()
    assert _walk_find_removed(projected) == []


def test_gemini_schema_preserves_properties_and_required() -> None:
    original = QualificationOutput.model_json_schema()
    projected = build_gemini_response_json_schema()

    assert _collect_property_maps(projected) == _collect_property_maps(original)
    assert _collect_required_maps(projected) == _collect_required_maps(original)


def test_gemini_schema_preserves_enums_and_const() -> None:
    original = QualificationOutput.model_json_schema()
    projected = build_gemini_response_json_schema()

    assert _collect_enum_maps(projected) == _collect_enum_maps(original)
    assert _collect_const_maps(projected) == _collect_const_maps(original)


def test_gemini_schema_preserves_refs_defs_additional_properties_types_and_anyof() -> None:
    original = QualificationOutput.model_json_schema()
    projected = build_gemini_response_json_schema()

    # Structural keys/values preserved.
    assert _collect_values_for_key(projected, "$ref") == _collect_values_for_key(original, "$ref")
    assert _collect_values_for_key(projected, "additionalProperties") == _collect_values_for_key(original, "additionalProperties")
    assert _collect_values_for_key(projected, "type") == _collect_values_for_key(original, "type")

    # anyOf structure preserved (e.g. nullable validation_question), but removed constraint
    # keys inside branches are expected to be absent.
    original_anyof = _collect_values_for_key(original, "anyOf")
    projected_anyof = _collect_values_for_key(projected, "anyOf")
    assert len(projected_anyof) == len(original_anyof)
    for orig_node, proj_node in zip(original_anyof, projected_anyof, strict=True):
        assert isinstance(orig_node, list) and isinstance(proj_node, list)
        assert len(proj_node) == len(orig_node)
        for orig_branch, proj_branch in zip(orig_node, proj_node, strict=True):
            assert orig_branch.get("type") == proj_branch.get("type")
            # Ensure only removed keys differ.
            for k in REMOVED_KEYS:
                assert k not in proj_branch
            for k, v in orig_branch.items():
                if k not in REMOVED_KEYS:
                    assert proj_branch.get(k) == v

    # $defs object exists and keeps same definition names.
    assert set(projected.get("$defs", {}).keys()) == set(original.get("$defs", {}).keys())


def test_gemini_schema_is_json_serializable() -> None:
    projected = build_gemini_response_json_schema()
    dumped = json.dumps(projected, ensure_ascii=False)
    assert isinstance(dumped, str)
    assert json.loads(dumped) == projected


def test_gemini_schema_is_deterministic() -> None:
    first = build_gemini_response_json_schema()
    second = build_gemini_response_json_schema()
    assert first == second
    assert json.dumps(first, ensure_ascii=False, sort_keys=True) == json.dumps(
        second, ensure_ascii=False, sort_keys=True
    )


def test_qualification_output_pydantic_validation_still_enforces_constraints() -> None:
    # Base valid payload (minimal but valid for original Pydantic contract).
    valid = {
        "schema_version": "ai-qualification-output.v1",
        "business_summary": "Український e-commerce бренд одягу з видимим каталогом.",
        "business_type": "ecommerce_retailer",
        "lead_qualification": {
            "summary": "Компанія релевантна для автоматизації e-commerce процесів.",
            "business_type": "ecommerce_retailer",
            "target_market_fit": {
                "fit": "good",
                "reason": "Український e-commerce сегмент.",
                "evidence_ids": ["page:title:1"],
            },
            "reasons": [
                {"text": "Є ознаки онлайн-каталогу.", "evidence_ids": ["signal:1"]}
            ],
            "ai_score": 74,
            "confidence": 0.68,
            "manual_review": {
                "required": False,
                "reason": "Достатньо доказів для первинної кваліфікації.",
                "evidence_ids": ["research:limitation:1"],
            },
        },
        "automation_opportunities": [],
        "risks_and_limitations": [
            {"text": "Аналіз лише homepage.", "evidence_ids": ["research:status:1"]}
        ],
        "reasoning_summary": "Висновок базується на видимих homepage-доказах.",
    }

    QualificationOutput.model_validate(valid)

    # ai_score > 100 must be rejected by original Pydantic contract.
    bad_score = copy.deepcopy(valid)
    bad_score["lead_qualification"]["ai_score"] = 101
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(bad_score)

    # confidence out of range must be rejected.
    bad_conf = copy.deepcopy(valid)
    bad_conf["lead_qualification"]["confidence"] = 1.5
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(bad_conf)

    # min_length constraint must remain enforced.
    bad_text = copy.deepcopy(valid)
    bad_text["business_summary"] = ""
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(bad_text)

    # minItems/maxItems constraints must remain enforced.
    bad_reasons = copy.deepcopy(valid)
    bad_reasons["lead_qualification"]["reasons"] = []
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(bad_reasons)

    too_many_opportunities = copy.deepcopy(valid)
    too_many_opportunities["automation_opportunities"] = [
        {
            "title": f"Opp {i}",
            "description": "Опис можливості.",
            "category": "order_processing",
            "basis": "inference",
            "evidence_ids": ["signal:1"],
            "confidence": 0.5,
            "validation_needed": True,
            "validation_question": "Що уточнити?",
        }
        for i in range(9)
    ]
    with pytest.raises(ValidationError):
        QualificationOutput.model_validate(too_many_opportunities)
