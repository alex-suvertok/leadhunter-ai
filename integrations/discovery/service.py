"""Discovery orchestration and company ingestion service."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Iterable
from urllib.parse import urlsplit

from django.db import IntegrityError, transaction

from apps.companies.models import Company, CompanySource, normalize_domain
from integrations.discovery.base import DiscoverySource
from integrations.discovery.schemas import SearchResult

logger = logging.getLogger(__name__)

# Conservative blocklist to avoid obvious non-store domains.
BLOCKED_DOMAINS = {
    "google.com",
    "www.google.com",
    "facebook.com",
    "instagram.com",
    "youtube.com",
    "t.me",
    "telegram.me",
    "twitter.com",
    "x.com",
    "linkedin.com",
    "pinterest.com",
    "wikipedia.org",
    "uk.wikipedia.org",
    "rozetka.com.ua",
    "prom.ua",
    "olx.ua",
    "allo.ua",
    "epicentrk.ua",
    "makeup.com.ua",
    "zakupka.com",
    "bigl.ua",
}

BLOCKED_DOMAIN_SUFFIXES = (
    ".google.com",
    ".facebook.com",
    ".instagram.com",
    ".youtube.com",
)


@dataclass(slots=True)
class DiscoverySummary:
    """Summary of a discovery run."""

    categories_searched: int = 0
    requests_used: int = 0
    request_budget: int = 0
    raw_results: int = 0
    unique_domains: int = 0
    new_companies: int = 0
    existing_companies: int = 0
    invalid_results: int = 0
    skipped_irrelevant: int = 0
    dry_run: bool = False
    candidates: list[dict] = field(default_factory=list)


class DiscoveryBudgetExhaustedError(RuntimeError):
    """Raised when the configured SerpApi request budget is exhausted."""


def _is_relevant_candidate(result: SearchResult) -> bool:
    """Heuristic filter for candidate e-commerce websites."""
    if not result.link or not result.domain:
        return False

    domain = result.domain.lower().strip()
    if domain in BLOCKED_DOMAINS:
        return False
    if any(domain.endswith(suffix) for suffix in BLOCKED_DOMAIN_SUFFIXES):
        return False

    # Only http(s) links.
    scheme = urlsplit(result.link).scheme.lower()
    if scheme not in {"http", "https"}:
        return False

    # Skip obvious non-company pages.
    lowered_link = result.link.lower()
    blocked_path_markers = ["/search", "/tag/", "/category/", "/blog/"]
    if any(marker in lowered_link for marker in blocked_path_markers):
        # Some real stores use /category/; keep heuristic light and do not over-block.
        # Only block blog-like markers.
        if "/blog/" in lowered_link:
            return False

    return True


def _company_name_from_title(title: str, domain: str | None) -> str:
    name = (title or "").strip()
    # Common separators in SERP titles.
    for sep in [" | ", " – ", " — ", " - ", " :: "]:
        if sep in name:
            name = name.split(sep)[0].strip()
            break
    if not name and domain:
        name = domain.split(".")[0].replace("-", " ").title()
    return name[:255] if name else (domain or "Unknown")[:255]


def _normalize_candidate(result: SearchResult) -> dict | None:
    domain = normalize_domain(result.link) or normalize_domain(result.domain)
    if not domain:
        return None
    candidate = {
        "name": _company_name_from_title(result.title, domain),
        "website": result.link.strip(),
        "domain": domain,
        "description": (result.snippet or "").strip() or None,
        "country": "Ukraine",
        "source_url": result.link.strip(),
        "raw_data": {
            "provider": result.source,
            "query": result.query,
            "position": result.position,
            "title": result.title,
            "link": result.link,
            "displayed_link": result.displayed_link,
            "snippet": result.snippet,
            "raw": result.raw,
        },
    }
    return candidate


def _build_source_raw_data(candidate: dict) -> dict:
    """Build CompanySource.raw_data preserving existing fields.

    - keeps all fields from candidate.raw_data
    - adds top-level category/query when missing in raw_data
    - does not overwrite existing raw_data values
    """
    raw = candidate.get("raw_data")
    raw_data: dict = dict(raw) if isinstance(raw, dict) else {}

    category = candidate.get("category")
    query = candidate.get("query")

    if "category" not in raw_data and category is not None:
        raw_data["category"] = category
    if "query" not in raw_data and query is not None:
        raw_data["query"] = query

    return raw_data


def collect_candidates(
    *,
    source: DiscoverySource,
    queries: Iterable[str],
    request_budget: int = 5,
    max_results: int = 50,
) -> tuple[list[dict], DiscoverySummary]:
    """Collect and deduplicate candidates using a bounded number of search requests.

    This function performs real API requests via ``source.search()``; callers must
    not use it during startup/migrations/tests without mocking.
    """
    if request_budget < 0:
        raise ValueError("request_budget must be >= 0")
    if max_results < 0:
        raise ValueError("max_results must be >= 0")

    summary = DiscoverySummary(request_budget=request_budget)
    seen_domains: set[str] = set()
    candidates: list[dict] = []

    query_list = [q.strip() for q in queries if isinstance(q, str) and q.strip()]
    if len(query_list) > request_budget:
        # Strict quota protection: never execute more requests than budget.
        query_list = query_list[:request_budget]

    for query in query_list:
        if summary.requests_used >= request_budget:
            raise DiscoveryBudgetExhaustedError("SerpApi request budget exhausted before query execution.")
        # One request per category/query.
        results = source.search(query, num_results=10)
        summary.requests_used += 1
        summary.categories_searched += 1
        summary.raw_results += len(results)

        for result in results:
            if not _is_relevant_candidate(result):
                summary.invalid_results += 1
                continue
            candidate = _normalize_candidate(result)
            if not candidate:
                summary.invalid_results += 1
                continue
            domain = candidate["domain"]
            if domain in seen_domains:
                continue
            seen_domains.add(domain)
            candidates.append(candidate)
            if len(candidates) >= max_results:
                summary.unique_domains = len(candidates)
                summary.candidates = candidates
                return candidates, summary

    summary.unique_domains = len(candidates)
    summary.candidates = candidates
    return candidates, summary


def ingest_candidates(
    candidates: list[dict],
    *,
    dry_run: bool = False,
    source_type: str = CompanySource.SourceType.SERPAPI,
) -> DiscoverySummary:
    """Ingest normalized candidate dicts into Company/CompanySource.

    Deduplicates by normalized domain and reuses existing Company records.
    """
    summary = DiscoverySummary(dry_run=dry_run)
    # Dedupe candidates defensively.
    deduped: list[dict] = []
    seen: set[str] = set()
    for candidate in candidates:
        domain = normalize_domain(candidate.get("domain") or candidate.get("website"))
        if not domain or domain in seen:
            continue
        seen.add(domain)
        normalized = dict(candidate)
        normalized["domain"] = domain
        deduped.append(normalized)

    summary.unique_domains = len(deduped)
    summary.candidates = deduped

    if dry_run:
        # No DB writes.
        existing_domains = set(
            Company.objects.filter(domain__in=seen).values_list("domain", flat=True)
        ) if seen else set()
        summary.existing_companies = len(existing_domains)
        summary.new_companies = len(seen - existing_domains)
        return summary

    if not deduped:
        return summary

    domains = [c["domain"] for c in deduped]
    existing_by_domain = {
        c.domain: c for c in Company.objects.filter(domain__in=domains).only("id", "domain", "name")
    }
    summary.existing_companies = len(existing_by_domain)

    to_create: list[Company] = []
    pending_sources: list[dict] = []
    for candidate in deduped:
        domain = candidate["domain"]
        if domain in existing_by_domain:
            continue
        to_create.append(
            Company(
                name=candidate["name"],
                website=candidate.get("website"),
                domain=domain,
                country=candidate.get("country") or "Ukraine",
                description=candidate.get("description"),
            )
        )
        pending_sources.append(candidate)

    # Normalize/validate before bulk_create (bulk_create bypasses save()).
    Company.prepare_for_bulk_create(to_create)

    created_companies: list[Company] = []
    if to_create:
        try:
            with transaction.atomic():
                created_companies = list(Company.objects.bulk_create(to_create))
        except IntegrityError:
            # Safe fallback for race/constraint conflicts: insert one by one.
            created_companies = []
            for company in to_create:
                try:
                    company.save()
                    created_companies.append(company)
                except IntegrityError:
                    existing = Company.objects.filter(domain=company.domain).first()
                    if existing is not None:
                        existing_by_domain[company.domain] = existing
                        summary.existing_companies += 1

    summary.new_companies = len(created_companies)

    # Refresh mapping for newly created companies.
    for company in created_companies:
        if company.domain:
            existing_by_domain[company.domain] = company

    source_rows: list[CompanySource] = []
    for candidate in deduped:
        company = existing_by_domain.get(candidate["domain"])
        if company is None:
            continue
        source_rows.append(
            CompanySource(
                company=company,
                source_type=source_type,
                source_url=candidate.get("source_url"),
                raw_data=_build_source_raw_data(candidate),
            )
        )

    if source_rows:
        # Avoid obvious duplicates under existing unique constraint (company, source_type, source_url) when external_id is null.
        existing_source_keys = set(
            CompanySource.objects.filter(
                company__domain__in=domains,
                source_type=source_type,
                external_id__isnull=True,
                source_url__in=[s.source_url for s in source_rows if s.source_url],
            ).values_list("company_id", "source_type", "source_url")
        )
        filtered = [
            s for s in source_rows
            if (s.company_id, s.source_type, s.source_url) not in existing_source_keys
        ]
        if filtered:
            try:
                CompanySource.objects.bulk_create(filtered, ignore_conflicts=True)
            except TypeError:
                # ignore_conflicts supported on PostgreSQL/Django; fallback for safety.
                for row in filtered:
                    try:
                        row.save()
                    except IntegrityError:
                        continue

    return summary
