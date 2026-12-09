"""Base interfaces for research providers."""

from __future__ import annotations

from typing import Protocol

from .schemas import ResearchResult


class ResearchProvider(Protocol):
    """Provider interface for researching a company website."""

    def research_company(self, company) -> ResearchResult:  # pragma: no cover - protocol
        ...
