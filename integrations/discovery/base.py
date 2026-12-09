"""Base interfaces for discovery sources."""

from __future__ import annotations

from typing import Protocol

from .schemas import SearchResult


class DiscoverySource(Protocol):
    """A search/discovery provider interface."""

    source_name: str

    def search(self, query: str, *, num_results: int = 10) -> list[SearchResult]:
        """Execute a single search query and return normalized results."""
        ...
