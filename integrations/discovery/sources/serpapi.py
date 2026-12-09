"""SerpApi Google search client."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any
from urllib import error, parse, request

from apps.companies.models import normalize_domain
from integrations.discovery.schemas import SearchResult

logger = logging.getLogger(__name__)


class SerpApiError(RuntimeError):
    """Base error for SerpApi client failures."""


class SerpApiConfigError(SerpApiError):
    """Raised when required configuration is missing or invalid."""


class SerpApiRequestError(SerpApiError):
    """Raised when a SerpApi request fails."""


class SerpApiRateLimitError(SerpApiRequestError):
    """Raised when SerpApi rate limits are hit."""


class SerpApiClient:
    """Small SerpApi client for Google organic search.

    Uses Python stdlib HTTP to avoid adding heavy dependencies.
    """

    source_name = "serpapi"
    endpoint = "https://serpapi.com/search.json"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
        backoff_seconds: float = 1.0,
        request_budget: int | None = None,
    ) -> None:
        self.api_key = (api_key or os.environ.get("SERPAPI_API_KEY", "")).strip()
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        budget_raw = os.environ.get("SERPAPI_REQUEST_BUDGET", "5") if request_budget is None else request_budget
        self.request_budget = int(budget_raw)
        self._requests_made = 0

    def _require_api_key(self) -> str:
        if not self.api_key:
            raise SerpApiConfigError(
                "SERPAPI_API_KEY is not configured. Set it in the environment/.env before running discovery."
            )
        return self.api_key

    def search(self, query: str, *, num_results: int = 10) -> list[SearchResult]:
        """Execute one SerpApi Google search and return normalized organic results."""
        api_key = self._require_api_key()
        params = {
            "engine": "google",
            "q": query,
            "gl": "ua",
            "hl": "uk",
            "google_domain": "google.com",
            "num": str(num_results),
            "api_key": api_key,
        }
        url = f"{self.endpoint}?{parse.urlencode(params)}"
        payload = self._request_json(url)
        return self._parse_results(payload, query=query)

    def _request_json(self, url: str) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if self._requests_made >= self.request_budget:
                # Critical safety guard: total actual HTTP attempts (including retries) must not exceed budget.
                raise SerpApiRateLimitError(
                    f"SerpApi request budget exhausted ({self._requests_made}/{self.request_budget} requests used)."
                )
            try:
                self._requests_made += 1
                req = request.Request(url, headers={"Accept": "application/json"})
                with request.urlopen(req, timeout=self.timeout_seconds) as resp:  # noqa: S310 - fixed SerpApi endpoint
                    raw = resp.read().decode("utf-8")
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise SerpApiRequestError("SerpApi returned invalid JSON.") from exc
                if not isinstance(data, dict):
                    raise SerpApiRequestError("SerpApi returned an unexpected response format.")

                # SerpApi can return error details in JSON with 200 status.
                if data.get("error"):
                    message = str(data.get("error"))
                    lower = message.lower()
                    if "invalid api key" in lower or "api key" in lower and "missing" in lower:
                        raise SerpApiConfigError(message)
                    raise SerpApiRequestError(message)
                return data

            except error.HTTPError as exc:
                status = exc.code
                body = ""
                try:
                    body = exc.read().decode("utf-8", errors="ignore")
                except Exception:
                    body = ""
                last_error = exc
                if status == 429:
                    if attempt < self.max_retries:
                        self._sleep(attempt)
                        continue
                    raise SerpApiRateLimitError("SerpApi rate limit exceeded (HTTP 429).") from exc
                if 500 <= status < 600:
                    if attempt < self.max_retries:
                        self._sleep(attempt)
                        continue
                    raise SerpApiRequestError(f"SerpApi server error (HTTP {status}).") from exc
                # Permanent client errors (including invalid key) - do not retry.
                detail = self._extract_error_message(body) or f"HTTP {status}"
                if status in (401, 403):
                    raise SerpApiConfigError(f"SerpApi authentication failed: {detail}") from exc
                raise SerpApiRequestError(f"SerpApi request failed: {detail}") from exc

            except (error.URLError, TimeoutError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    self._sleep(attempt)
                    continue
                raise SerpApiRequestError("Network error while calling SerpApi.") from exc

            except SerpApiConfigError:
                # Never retry invalid config/auth errors.
                raise
            except SerpApiRequestError:
                # JSON/response-format errors are not transient.
                raise

        if self._requests_made >= self.request_budget:
            raise SerpApiRateLimitError(
                f"SerpApi request budget exhausted ({self._requests_made}/{self.request_budget} requests used)."
            ) from last_error
        raise SerpApiRequestError("SerpApi request failed after retries.") from last_error

    def _sleep(self, attempt: int) -> None:
        # Do not sleep/retry if the next HTTP attempt would exceed the total budget.
        if self._requests_made >= self.request_budget:
            return
        # Small bounded backoff (attempt 0 -> 1s, attempt 1 -> 2s by default).
        delay = self.backoff_seconds * (2**attempt)
        time.sleep(delay)

    @staticmethod
    def _extract_error_message(body: str) -> str | None:
        if not body:
            return None
        try:
            data = json.loads(body)
        except Exception:
            return None
        if isinstance(data, dict) and data.get("error"):
            return str(data["error"])
        return None

    def _parse_results(self, payload: dict[str, Any], *, query: str) -> list[SearchResult]:
        organic = payload.get("organic_results") or []
        if not isinstance(organic, list):
            return []

        results: list[SearchResult] = []
        for item in organic:
            if not isinstance(item, dict):
                continue
            link = item.get("link")
            title = item.get("title")
            if not isinstance(link, str) or not link.strip():
                continue
            if not isinstance(title, str) or not title.strip():
                # Keep record traceable but skip untitled junk.
                continue

            domain = normalize_domain(link)
            snippet = item.get("snippet") if isinstance(item.get("snippet"), str) else None
            displayed_link = (
                item.get("displayed_link") if isinstance(item.get("displayed_link"), str) else None
            )
            position = item.get("position") if isinstance(item.get("position"), int) else None

            results.append(
                SearchResult(
                    title=title.strip(),
                    link=link.strip(),
                    domain=domain,
                    snippet=snippet.strip() if snippet else None,
                    displayed_link=displayed_link.strip() if displayed_link else None,
                    position=position,
                    query=query,
                    source=self.source_name,
                    raw={
                        "position": position,
                        "title": title.strip(),
                        "link": link.strip(),
                        "displayed_link": displayed_link,
                        "snippet": snippet,
                        "source": item.get("source"),
                    },
                )
            )
        return results
