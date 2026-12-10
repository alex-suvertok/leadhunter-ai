"""Research companies without a successful CompanyResearch record (bulk, sequential).

Composes the existing WebsiteResearchService / research_and_persist_company();
no fetch/parse/persist logic is duplicated here. Dry-run is preview-only:
no HTTP requests and no database writes.
"""

from __future__ import annotations

import time

from django.core.management.base import BaseCommand, CommandError

from apps.companies.models import Company, CompanyResearch
from integrations.research.persistence import research_and_persist_company
from integrations.research.service import WebsiteResearchService


class Command(BaseCommand):
    help = (
        "Research companies that have never been researched, sequentially. "
        "Default selection excludes any company with existing CompanyResearch history. "
        "--dry-run previews the selection only: no HTTP requests and no database writes "
        "(unlike research_company --dry-run, which fetches without persisting)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Process at most N eligible companies (ordered by ID).",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Preview eligible companies only; no HTTP requests, no writes.",
        )
        parser.add_argument(
            "--delay",
            type=float,
            default=0.5,
            help="Seconds to wait between companies (default: 0.5).",
        )
        parser.add_argument(
            "--company-id",
            action="append",
            type=int,
            default=None,
            metavar="ID",
            help="Restrict to this company ID (repeatable); eligibility rules still apply.",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        delay = options["delay"]
        dry_run = options["dry_run"]
        company_ids = options["company_id"]

        if limit is not None and limit < 1:
            raise CommandError("--limit must be a positive integer.")
        if delay < 0:
            raise CommandError("--delay must be >= 0.")

        total_companies = Company.objects.count()
        queryset = Company.objects.order_by("id")
        if company_ids:
            # Explicit selection: allow retrying previously failed/blocked/
            # unsupported companies, but never reprocess successful ones.
            queryset = queryset.filter(pk__in=company_ids).exclude(
                research_runs__status=CompanyResearch.Status.SUCCESS
            )
        else:
            # Default bulk selection: only never-researched companies.
            # Any existing CompanyResearch history (any status) excludes the
            # company from normal bulk execution; history itself is preserved.
            queryset = queryset.exclude(
                id__in=CompanyResearch.objects.values("company_id")
            )
        eligible_ids = list(queryset.values_list("id", flat=True))
        selected_ids = eligible_ids[:limit] if limit is not None else eligible_ids
        skipped_by_selection = total_companies - len(eligible_ids)

        summary = {
            "selected": len(selected_ids),
            "processed": 0,
            "success": 0,
            "failed": 0,
            "blocked": 0,
            "unsupported": 0,
            "skipped": skipped_by_selection,
            "unexpected_errors": 0,
        }

        if dry_run:
            self.stdout.write(
                self.style.WARNING(
                    f"Dry-run: {len(selected_ids)} eligible companies selected "
                    f"(no HTTP requests, no database writes)."
                )
            )
            for cid in selected_ids:
                company = Company.objects.get(pk=cid)
                label = company.domain or company.website or company.name
                self.stdout.write(f"  would research company id={cid} ({label})")
            self._print_summary(summary)
            return

        service = WebsiteResearchService()
        for index, cid in enumerate(selected_ids):
            company = Company.objects.get(pk=cid)
            label = company.domain or company.website or company.name

            # Re-evaluate eligibility immediately before processing.
            if CompanyResearch.objects.filter(
                company_id=cid, status=CompanyResearch.Status.SUCCESS
            ).exists():
                summary["skipped"] += 1
                self.stdout.write(f"[{index + 1}/{len(selected_ids)}] id={cid} ({label}) -> skipped (already successful)")
                continue

            summary["processed"] += 1
            try:
                record = research_and_persist_company(company, service=service)
            except Exception as exc:  # per-company isolation: never abort the batch
                summary["unexpected_errors"] += 1
                self.stdout.write(
                    self.style.ERROR(
                        f"[{index + 1}/{len(selected_ids)}] id={cid} ({label}) -> error ({type(exc).__name__})"
                    )
                )
            else:
                status = str(record.status)
                if status in summary:
                    summary[status] += 1
                self.stdout.write(
                    f"[{index + 1}/{len(selected_ids)}] id={cid} ({label}) -> {status} (research_id={record.id})"
                )

            if delay and index < len(selected_ids) - 1:
                time.sleep(delay)

        self._print_summary(summary)

    def _print_summary(self, summary: dict) -> None:
        self.stdout.write(self.style.SUCCESS("Summary:"))
        for key in (
            "selected",
            "processed",
            "success",
            "failed",
            "blocked",
            "unsupported",
            "skipped",
            "unexpected_errors",
        ):
            self.stdout.write(f"  {key}: {summary[key]}")
