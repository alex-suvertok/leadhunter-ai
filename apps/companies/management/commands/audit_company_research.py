"""Read-only audit of latest successful website research quality per company.

No HTTP requests, no writes. Classification rules are centralized constants below
so they can be adjusted without touching evaluation flow.
"""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError

from apps.companies.models import Company, CompanyResearch
from integrations.research.quality import (
    MIN_DETECTED_SIGNALS_READY,
    MIN_TEXT_LENGTH_INSUFFICIENT,
    MIN_TEXT_LENGTH_READY,
    _is_detected,
    _signal_items,
    evaluate_research_quality,
)

# Thresholds are re-exported for compatibility; canonical definitions live in
# integrations/research/quality.py (shared with the qualification gate).
__all__ = ["MIN_TEXT_LENGTH_READY", "MIN_TEXT_LENGTH_INSUFFICIENT", "MIN_DETECTED_SIGNALS_READY"]
SOCIAL_LINK_MARKERS = (
    "facebook.",
    "instagram.",
    "tiktok.",
    "youtube.",
    "linkedin.",
    "t.me/",
    "telegram",
    "viber.",
)
CONTACT_SIGNAL_KEYS = {
    "phone": "support_phone",
    "email": "support_email",
    "contact_form": "support_contact_form",
}


def evaluate_company(company: Company) -> dict:
    """Evaluate the latest successful research record for one company (read-only)."""
    record = (
        CompanyResearch.objects.filter(company=company, status=CompanyResearch.Status.SUCCESS)
        .order_by("-created_at", "-id")
        .first()
    )
    base = {
        "company_id": company.id,
        "company_name": company.name,
        "domain": company.domain,
        "latest_success_research_id": None,
        "research_status": "none",
        "text_length": 0,
        "signals_extracted": 0,
        "signals_detected": 0,
        "contact": {"phone": False, "email": False, "contact_form": False},
        "social_link_count": 0,
        "ecommerce_detected": [],
        "tech_detected": [],
        "readiness": "research_failed",
        "reasons": ["no successful CompanyResearch record"],
    }
    if record is None:
        return base

    page_data = record.page_data if isinstance(record.page_data, dict) else {}
    items = _signal_items(record.signals)
    detected_items = [i for i in items if _is_detected(i)]
    quality = evaluate_research_quality(record)
    text_length = quality.text_length
    external_links = page_data.get("external_links") if isinstance(page_data.get("external_links"), list) else []
    social_count = sum(
        1
        for url in external_links
        if isinstance(url, str) and any(marker in url.lower() for marker in SOCIAL_LINK_MARKERS)
    )
    detected_by_key = {i.get("key"): i for i in detected_items}

    readiness = quality.readiness
    reasons = list(quality.reasons)

    base.update(
        {
            "latest_success_research_id": record.id,
            "research_status": "success",
            "text_length": text_length,
            "signals_extracted": len(items),
            "signals_detected": len(detected_items),
            "contact": {
                label: key in detected_by_key for label, key in CONTACT_SIGNAL_KEYS.items()
            },
            "social_link_count": social_count,
            "ecommerce_detected": sorted(
                str(i["key"]) for i in detected_items if i.get("category") == "ecommerce" and i.get("key")
            ),
            "tech_detected": sorted(
                str(i["key"]) for i in detected_items if i.get("category") == "integrations" and i.get("key")
            ),
            "readiness": readiness,
            "reasons": reasons,
        }
    )
    return base


def build_report() -> dict:
    companies = [evaluate_company(c) for c in Company.objects.order_by("id")]
    ready = sum(1 for c in companies if c["readiness"] == "ready")
    summary = {
        "total_companies": len(companies),
        "successful_research_count": sum(1 for c in companies if c["latest_success_research_id"] is not None),
        "ready": ready,
        "needs_review": sum(1 for c in companies if c["readiness"] == "needs_review"),
        "insufficient_data": sum(1 for c in companies if c["readiness"] == "insufficient_data"),
        "research_failed": sum(1 for c in companies if c["readiness"] == "research_failed"),
        "readiness_percentage": round(ready / len(companies) * 100, 1) if companies else 0.0,
    }
    return {"summary": summary, "companies": companies}


class Command(BaseCommand):
    help = "Read-only audit of latest successful CompanyResearch quality per company."

    def add_arguments(self, parser):
        parser.add_argument(
            "--format",
            choices=["console", "json"],
            default="console",
            dest="format",
            help="Output format (default: console).",
        )
        parser.add_argument(
            "--output-file",
            default=None,
            help="Also write the rendered report to this file path.",
        )

    def handle(self, *args, **options):
        report = build_report()
        if options["format"] == "json":
            rendered = json.dumps(report, ensure_ascii=False, indent=2)
        else:
            rendered = self._render_console(report)

        if options["output_file"]:
            try:
                with open(options["output_file"], "w", encoding="utf-8") as fh:
                    fh.write(rendered + "\n")
            except OSError as exc:
                raise CommandError(f"Cannot write output file: {options['output_file']}") from exc

        self.stdout.write(rendered)

    def _render_console(self, report: dict) -> str:
        s = report["summary"]
        lines = [
            "Company Research Quality Audit",
            f"Total companies: {s['total_companies']}",
            f"Successful research: {s['successful_research_count']}",
            f"Ready: {s['ready']}",
            f"Needs review: {s['needs_review']}",
            f"Insufficient data: {s['insufficient_data']}",
            f"Research failed: {s['research_failed']}",
            f"Readiness: {s['readiness_percentage']}%",
            "",
        ]
        for c in report["companies"]:
            contact = ",".join(k for k, v in c["contact"].items() if v) or "-"
            lines.append(
                f"#{c['company_id']} {c['company_name']} ({c['domain'] or '-'}) "
                f"research={c['latest_success_research_id'] or '-'} status={c['research_status']} "
                f"text={c['text_length']} signals={c['signals_detected']}/{c['signals_extracted']} "
                f"contact={contact} social={c['social_link_count']} "
                f"readiness={c['readiness']} reasons={'; '.join(c['reasons'])}"
            )
        return "\n".join(lines)
