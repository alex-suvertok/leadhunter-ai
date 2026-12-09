"""Schemas for discovery integrations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class SearchResult:
    """Normalized search result returned by a discovery source."""

    title: str
    link: str
    domain: str | None
    snippet: str | None = None
    displayed_link: str | None = None
    position: int | None = None
    query: str | None = None
    source: str = "serpapi"
    raw: dict[str, Any] = field(default_factory=dict)
