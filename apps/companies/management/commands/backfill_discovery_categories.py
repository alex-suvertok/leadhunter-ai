"""Backfill missing category/query in CompanySource.raw_data from discovery JSON."""

from __future__ import annotations

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.companies.models import Company, CompanySource, normalize_domain


class Command(BaseCommand):
    help = (
        "Backfill missing CompanySource.raw_data.category/query from a discovery_results.json file. "
        "No SerpApi calls, no imports, no model changes."
    )

    def add_arguments(self, parser):
        parser.add_argument("--input-file", required=True, help="Path to discovery_results.json")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Show what would be updated without writing to the database.",
        )

    def handle(self, *args, **options):
        input_file: str = options["input_file"]
        dry_run: bool = options["dry_run"]

        path = Path(input_file)
        if not path.exists():
            raise CommandError(f"Input file not found: {input_file}")

        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CommandError(f"Input file is not valid JSON: {exc}") from exc

        if isinstance(payload, dict):
            candidates = payload.get("candidates", [])
        elif isinstance(payload, list):
            candidates = payload
        else:
            raise CommandError("Input JSON must be an object with 'candidates' or a list.")

        if not isinstance(candidates, list):
            raise CommandError("JSON 'candidates' must be a list.")

        stats = {
            "candidates_in_json": len(candidates),
            "companies_found": 0,
            "sources_found": 0,
            "would_update": 0,
            "updated": 0,
            "skipped_already_present": 0,
            "not_found": 0,
            "ambiguous": 0,
            "errors": 0,
        }

        self.stdout.write(f"Reading backfill candidates from {input_file}...")
        if dry_run:
            self.stdout.write(self.style.WARNING("Dry-run enabled: no DB writes will be performed."))

        def process() -> None:
            for index, candidate in enumerate(candidates):
                if not isinstance(candidate, dict):
                    stats["errors"] += 1
                    self.stdout.write(self.style.WARNING(f"[{index}] Skipped: candidate is not an object"))
                    continue

                raw_domain = candidate.get("domain") or candidate.get("website")
                domain = normalize_domain(raw_domain)
                category = candidate.get("category")
                query = candidate.get("query")
                source_url = candidate.get("source_url")

                if not domain:
                    stats["not_found"] += 1
                    self.stdout.write(self.style.WARNING(f"[{index}] Skipped: missing/invalid domain ({raw_domain!r})"))
                    continue

                companies = list(Company.objects.filter(domain=domain).only("id", "domain", "name"))
                if len(companies) == 0:
                    stats["not_found"] += 1
                    self.stdout.write(self.style.WARNING(f"[{index}] Company not found for domain={domain}"))
                    continue
                if len(companies) > 1:
                    stats["ambiguous"] += 1
                    self.stdout.write(
                        self.style.WARNING(
                            f"[{index}] Ambiguous company match for domain={domain} (count={len(companies)})"
                        )
                    )
                    continue

                company = companies[0]
                stats["companies_found"] += 1

                sources_qs = CompanySource.objects.filter(company=company, source_type=CompanySource.SourceType.SERPAPI)
                sources = list(sources_qs.only("id", "source_url", "raw_data", "company_id"))
                if not sources:
                    stats["not_found"] += 1
                    self.stdout.write(self.style.WARNING(f"[{index}] SerpApi CompanySource not found for domain={domain}"))
                    continue

                selected = None
                if len(sources) == 1:
                    selected = sources[0]
                else:
                    # Try to disambiguate by source_url when multiple serpapi sources exist.
                    by_url = [s for s in sources if source_url and s.source_url == source_url]
                    if len(by_url) == 1:
                        selected = by_url[0]
                    else:
                        stats["ambiguous"] += 1
                        self.stdout.write(
                            self.style.WARNING(
                                f"[{index}] Ambiguous CompanySource match for domain={domain} "
                                f"(sources={len(sources)}, source_url_match={len(by_url)})"
                            )
                        )
                        continue

                stats["sources_found"] += 1

                raw_data = dict(selected.raw_data) if isinstance(selected.raw_data, dict) else {}
                changed = False

                if "category" not in raw_data and category is not None:
                    raw_data["category"] = category
                    changed = True
                if "query" not in raw_data and query is not None:
                    raw_data["query"] = query
                    changed = True

                if not changed:
                    stats["skipped_already_present"] += 1
                    continue

                stats["would_update"] += 1
                if dry_run:
                    self.stdout.write(f"[DRY-RUN] Would update source_id={selected.id} domain={domain}")
                    continue

                selected.raw_data = raw_data
                selected.save(update_fields=["raw_data"])
                stats["updated"] += 1
                self.stdout.write(f"Updated source_id={selected.id} domain={domain}")

        if dry_run:
            process()
        else:
            with transaction.atomic():
                process()

        self.stdout.write("")
        self.stdout.write(self.style.SUCCESS("Backfill completed." if not dry_run else "Backfill dry-run completed."))
        self.stdout.write("")
        self.stdout.write(f"Candidates in JSON: {stats['candidates_in_json']}")
        self.stdout.write(f"Companies found: {stats['companies_found']}")
        self.stdout.write(f"CompanySources found: {stats['sources_found']}")
        if dry_run:
            self.stdout.write(f"Would update: {stats['would_update']}")
        else:
            self.stdout.write(f"Updated: {stats['updated']}")
        self.stdout.write(f"Skipped (already present): {stats['skipped_already_present']}")
        self.stdout.write(f"Not found: {stats['not_found']}")
        self.stdout.write(f"Ambiguous matches: {stats['ambiguous']}")
        self.stdout.write(f"Errors: {stats['errors']}")
        if dry_run:
            self.stdout.write("")
            self.stdout.write("Dry-run mode: no records were changed.")
