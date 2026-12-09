"""Schemas for website research results."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class ResearchStatus(StrEnum):
    SUCCESS = "success"
    FAILED = "failed"
    BLOCKED = "blocked"
    UNSUPPORTED = "unsupported"


@dataclass(slots=True)
class ResearchError:
    code: str
    message: str


@dataclass(slots=True)
class ResearchPage:
    requested_url: str
    final_url: str | None = None
    status_code: int | None = None
    content_type: str | None = None
    title: str | None = None
    meta_description: str | None = None
    canonical_url: str | None = None
    h1: list[str] = field(default_factory=list)
    h2: list[str] = field(default_factory=list)
    visible_text: str = ""
    internal_links: list[str] = field(default_factory=list)
    external_links: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ResearchResult:
    company_id: int | None
    domain: str | None
    website_url: str | None
    status: ResearchStatus
    page: ResearchPage | None = None
    error: ResearchError | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    signals: dict[str, Any] | None = None

    @property
    def ok(self) -> bool:
        return self.status == ResearchStatus.SUCCESS
