"""Run website research for a single company and persist the result."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from apps.companies.models import Company
from integrations.research.persistence import research_and_persist_company
from integrations.research.service import WebsiteResearchService


class Command(BaseCommand):
    help = (
        "Research a single company's homepage and persist the result. "
        "WARNING: performs an external HTTP request to the company's website (no SerpApi)."
    )

    def add_arguments(self, parser):
        parser.add_argument("--company-id", type=int, required=True, help="Company ID to research.")
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Run research but do not persist a CompanyResearch record.",
        )

    def handle(self, *args, **options):
        company_id: int = options["company_id"]
        dry_run: bool = options["dry_run"]

        try:
            company = Company.objects.get(pk=company_id)
        except Company.DoesNotExist as exc:
            raise CommandError(f"Company with id={company_id} does not exist.") from exc

        self.stdout.write(
            self.style.WARNING(
                f"Researching company id={company.id} ({company.domain or company.website or company.name}). "
                "This will make an external HTTP request to the company's website."
            )
        )
        if dry_run:
            self.stdout.write(self.style.WARNING("Dry-run enabled: result will NOT be persisted."))

        service = WebsiteResearchService()
        if dry_run:
            result = service.research_company(company)
            signals = result.signals or {}
            meta = signals.get("metadata", {}) if isinstance(signals, dict) else {}
            detected = meta.get("detected", 0)
            total = meta.get("total", 0)
            status = result.status.value
            error = f"{result.error.code}: {result.error.message}" if result.error else "-"
            self.stdout.write(self.style.SUCCESS("Research completed (dry-run)."))
            self.stdout.write(f"Company: {company.id} {company.name}")
            self.stdout.write(f"Status: {status}")
            self.stdout.write(f"Signals: {detected}/{total} detected")
            self.stdout.write("Duration ms: -")
            self.stdout.write(f"Error: {error}")
            return

        record = research_and_persist_company(company, service=service)
        signals = record.signals or {}
        meta = signals.get("metadata", {}) if isinstance(signals, dict) else {}
        detected = meta.get("detected", 0)
        total = meta.get("total", 0)

        self.stdout.write(self.style.SUCCESS("Research completed and persisted."))
        self.stdout.write(f"Company: {company.id} {company.name}")
        self.stdout.write(f"Research ID: {record.id}")
        self.stdout.write(f"Status: {record.status}")
        self.stdout.write(f"Signals: {detected}/{total} detected")
        self.stdout.write(f"Duration ms: {record.duration_ms if record.duration_ms is not None else '-'}")
        err = f"{record.error_code}: {record.error_message}" if record.error_code or record.error_message else "-"
        self.stdout.write(f"Error: {err}")
