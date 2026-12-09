"""Discover company candidates via SerpApi and ingest them."""

from __future__ import annotations

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.companies.models import DiscoveryCategory
from integrations.discovery.service import collect_candidates, ingest_candidates
from integrations.discovery.sources.serpapi import (
    SerpApiClient,
    SerpApiConfigError,
    SerpApiError,
)


class Command(BaseCommand):
    help = "Discover e-commerce companies using configured active categories and SerpApi."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Run discovery and show summary without writing to DB (still consumes SerpApi requests).",
        )
        parser.add_argument(
            "--max-results",
            type=int,
            default=50,
            help="Maximum unique candidate websites to collect (default: 50).",
        )
        parser.add_argument(
            "--request-budget",
            type=int,
            default=None,
            help="Maximum SerpApi requests for this run (default: settings.SERPAPI_REQUEST_BUDGET, usually 5).",
        )
        parser.add_argument(
            "--output-file",
            type=str,
            help="Save collected discovery results to a JSON file (useful with --dry-run).",
        )
        parser.add_argument(
            "--import-file",
            type=str,
            help="Import previously saved discovery JSON and ingest into DB without SerpApi HTTP requests.",
        )

    def handle(self, *args, **options):
        dry_run: bool = options["dry_run"]
        max_results: int = options["max_results"]
        budget_opt = options["request_budget"]
        output_file: str | None = options.get("output_file")
        import_file: str | None = options.get("import_file")
        request_budget: int = int(
            budget_opt if budget_opt is not None else getattr(settings, "SERPAPI_REQUEST_BUDGET", 5)
        )

        if max_results < 0:
            raise CommandError("--max-results must be >= 0")
        if request_budget < 0:
            raise CommandError("--request-budget must be >= 0")
        if request_budget > getattr(settings, "SERPAPI_REQUEST_BUDGET_HARD_MAX", 5):
            # Safety guard for the experiment: prevent accidental quota burn.
            raise CommandError(
                f"Requested budget {request_budget} exceeds hard max {getattr(settings, 'SERPAPI_REQUEST_BUDGET_HARD_MAX', 5)}. "
                "Increase SERPAPI_REQUEST_BUDGET_HARD_MAX intentionally if needed."
            )

        if import_file:
            self._handle_import(import_file=import_file, dry_run=dry_run)
            return

        categories = list(
            DiscoveryCategory.objects.filter(is_active=True).order_by("name").only("id", "name", "search_queries")
        )
        if not categories:
            raise CommandError("No active discovery categories found. Seed categories or activate them in Django Admin.")

        # Use exactly one query per selected category (budget-limited).
        queries: list[str] = []
        selected_categories: list[str] = []
        for category in categories:
            if len(queries) >= request_budget:
                break
            category_queries = [q for q in (category.search_queries or []) if isinstance(q, str) and q.strip()]
            if not category_queries:
                self.stdout.write(self.style.WARNING(f"Skipping category '{category.name}': no valid search queries."))
                continue
            queries.append(category_queries[0].strip())
            selected_categories.append(category.name)

        if not queries:
            raise CommandError("Active categories have no valid search queries.")

        client = SerpApiClient(request_budget=request_budget)

        self.stdout.write("Starting discovery...")
        self.stdout.write(f"Selected categories ({len(selected_categories)}): {', '.join(selected_categories)}")
        self.stdout.write(f"Request budget: {request_budget} (max {max_results} unique domains)")
        if dry_run:
            self.stdout.write(self.style.WARNING("Dry-run enabled: no DB writes will be performed. API requests WILL still be consumed."))

        try:
            candidates, discovery_summary = collect_candidates(
                source=client,
                queries=queries,
                request_budget=request_budget,
                max_results=max_results,
            )
        except SerpApiConfigError as exc:
            raise CommandError(str(exc)) from exc
        except SerpApiError as exc:
            raise CommandError(f"Discovery failed: {exc}") from exc

        # Attach category metadata for traceability/export and ingestion.
        query_to_category = {q: name for q, name in zip(queries, selected_categories)}
        for candidate in candidates:
            raw = candidate.get("raw_data") or {}
            query = raw.get("query") or candidate.get("query")
            candidate["category"] = query_to_category.get(query)
            candidate.setdefault("query", query)
            # Ensure category is available inside raw_data for CompanySource persistence.
            if isinstance(candidate.get("raw_data"), dict):
                candidate["raw_data"].setdefault("category", candidate["category"])
                if query is not None:
                    candidate["raw_data"].setdefault("query", query)

        if output_file:
            self._write_output_file(
                output_file=output_file,
                queries=queries,
                selected_categories=selected_categories,
                request_budget=request_budget,
                max_results=max_results,
                candidates=candidates,
            )
            self.stdout.write(self.style.SUCCESS(f"Saved discovery results to {output_file}"))

        ingest_summary = ingest_candidates(candidates, dry_run=dry_run)

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("Discovery completed."))
        self.stdout.write("")
        self.stdout.write(f"Categories searched: {discovery_summary.categories_searched}")
        self.stdout.write(
            f"SerpApi requests used: {discovery_summary.requests_used} / {discovery_summary.request_budget}"
        )
        self.stdout.write(f"Raw search results: {discovery_summary.raw_results}")
        self.stdout.write(f"Unique domains: {ingest_summary.unique_domains}")
        self.stdout.write(f"New companies created: {ingest_summary.new_companies}")
        self.stdout.write(f"Existing companies skipped: {ingest_summary.existing_companies}")
        self.stdout.write(f"Invalid results skipped: {discovery_summary.invalid_results}")
        if dry_run:
            self.stdout.write("")
            self.stdout.write("Dry-run mode: no companies or sources were written.")

    def _write_output_file(
        self,
        *,
        output_file: str,
        queries: list[str],
        selected_categories: list[str],
        request_budget: int,
        max_results: int,
        candidates: list[dict],
    ) -> None:
        payload = {
            "version": 1,
            "source": "serpapi",
            "request_budget": request_budget,
            "max_results": max_results,
            "queries": [
                {"category": category, "query": query}
                for category, query in zip(selected_categories, queries)
            ],
            "candidates": candidates,
        }
        path = Path(output_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def _handle_import(self, *, import_file: str, dry_run: bool) -> None:
        path = Path(import_file)
        if not path.exists():
            raise CommandError(f"Import file not found: {import_file}")

        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CommandError(f"Import file is not valid JSON: {exc}") from exc

        if isinstance(payload, list):
            candidates = payload
        elif isinstance(payload, dict):
            candidates = payload.get("candidates", [])
        else:
            raise CommandError("Import file must contain a JSON object or a list of candidates.")

        if not isinstance(candidates, list):
            raise CommandError("Import file 'candidates' must be a list.")

        self.stdout.write(f"Importing discovery candidates from {import_file}...")
        if dry_run:
            self.stdout.write(self.style.WARNING("Dry-run enabled: no DB writes will be performed. No SerpApi requests will be made."))

        # Uses the same normalization/deduplication/validation path as normal ingestion.
        ingest_summary = ingest_candidates(candidates, dry_run=dry_run)

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("Discovery import completed."))
        self.stdout.write("")
        self.stdout.write("SerpApi requests used: 0 / 0")
        self.stdout.write(f"Unique domains: {ingest_summary.unique_domains}")
        self.stdout.write(f"New companies created: {ingest_summary.new_companies}")
        self.stdout.write(f"Existing companies skipped: {ingest_summary.existing_companies}")
        if dry_run:
            self.stdout.write("")
            self.stdout.write("Dry-run mode: no companies or sources were written.")
