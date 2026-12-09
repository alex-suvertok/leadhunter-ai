"""Gemini-compatible JSON Schema projection for AI qualification.

This module builds a simplified JSON Schema for Gemini Structured Output.
The full Pydantic QualificationOutput contract remains the source of truth
for local validation and must not be replaced by this projection.
"""

from __future__ import annotations

import copy
from typing import Any

from integrations.qualification.schemas import QualificationOutput

_REMOVED_CONSTRAINT_KEYS = {
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "minItems",
    "maxItems",
    "title",
    "description",
}


def _strip_keys(node: Any) -> Any:
    if isinstance(node, dict):
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in _REMOVED_CONSTRAINT_KEYS:
                continue
            if key == "properties" and isinstance(value, dict):
                # Preserve property names even when a field is named "title"/"description".
                out[key] = {
                    prop_name: _strip_keys(prop_schema)
                    for prop_name, prop_schema in value.items()
                }
            else:
                out[key] = _strip_keys(value)
        return out
    if isinstance(node, list):
        return [_strip_keys(item) for item in node]
    return node


def build_gemini_response_json_schema() -> dict[str, Any]:
    """Return a Gemini-oriented JSON Schema projection.

    The schema is derived from ``QualificationOutput.model_json_schema()`` and
    deep-copied before simplification so the original Pydantic schema is never
    mutated.
    """
    schema = copy.deepcopy(QualificationOutput.model_json_schema())
    projected = _strip_keys(schema)
    if not isinstance(projected, dict):
        raise TypeError("Projected JSON Schema must be a dictionary.")
    return projected
