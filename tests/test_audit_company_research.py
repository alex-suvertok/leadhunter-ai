"""Tests for audit_company_research command (Phase 6.1). Read-only, fixtures only."""

from __future__ import annotations

import io
import json

import pytest
from django.core.management import call_command

from apps.companies.models import Company, CompanyResearch


def _company(n: int) -> Company:
    return Company.objects.create(name=f"Co {n}", domain=f"co{n}.example.ua", website=f"https://co{n}.example.ua")


def _signals(detected_keys: list[str]) -> dict:
    all_keys = ["ecom_product_catalog", "support_phone", "support_email", "integrations_crm"]
    items = [
        {"key": k, "category": "ecommerce" if k.startswith("ecom") else ("support" if k.startswith("support") else "integrations"),
         "detected": k in detected_keys, "status": "detected" if k in detected_keys else "not_detected"}
        for k in all_keys
    ]
    return {"source_url": "https://x.example/", "signals": items,
            "metadata": {"total": len(items), "detected": len(detected_keys), "not_detected": 0, "unknown": 0}}


def _research(company, status="success", *, text_len=1000, title="Shop", detected=("ecom_product_catalog", "support_phone", "support_email")):
    return CompanyResearch.objects.create(
        company=company,
        status=status,
        requested_url=company.website,
        final_url=company.website,
        page_data={
            "requested_url": company.website, "final_url": company.website, "status_code": 200,
            "content_type": "text/html; charset=utf-8", "title": title, "meta_description": "desc",
            "canonical_url": company.website, "h1": ["H"], "h2": [],
            "visible_text": "x" * text_len, "internal_links": [], "external_links": ["https://facebook.com/co"],
        },
        signals=_signals(list(detected)),
    )


def _run_json(monkeypatch=None, *args):
    out = io.StringIO()
    call_command("audit_company_research", "--format", "json", *args, stdout=out)
    return json.loads(out.getvalue())


@pytest.mark.django_db
def test_latest_successful_selected_over_older_and_newer_failed():
    c = _company(1)
    older = _research(c, text_len=1200)
    newer = _research(c, text_len=900)
    _research(c, status="failed", text_len=0, detected=())
    report = _run_json()
    row = report["companies"][0]
    assert row["latest_success_research_id"] == newer.id != older.id
    assert row["research_status"] == "success"


@pytest.mark.django_db
def test_company_without_success_is_research_failed():
    c = _company(1)
    _research(c, status="blocked", text_len=0, detected=())
    row = _run_json()["companies"][0]
    assert row["readiness"] == "research_failed"
    assert row["latest_success_research_id"] is None


@pytest.mark.django_db
def test_ready_classification():
    _research(_company(1))  # text 1000, title, 3 detected
    row = _run_json()["companies"][0]
    assert row["readiness"] == "ready"
    assert row["contact"] == {"phone": True, "email": True, "contact_form": False}
    assert row["social_link_count"] == 1
    assert row["ecommerce_detected"] == ["ecom_product_catalog"]


@pytest.mark.django_db
def test_needs_review_classification():
    # text ok (>=500), title present, but only 2 detected signals
    _research(_company(1), text_len=900, detected=("ecom_product_catalog", "support_phone"))
    row = _run_json()["companies"][0]
    assert row["readiness"] == "needs_review"
    assert any("detected_signals" in r for r in row["reasons"])


@pytest.mark.django_db
def test_insufficient_data_classification():
    _research(_company(1), text_len=50, title="", detected=())
    row = _run_json()["companies"][0]
    assert row["readiness"] == "insufficient_data"


@pytest.mark.django_db
def test_empty_success_record_is_insufficient():
    c = _company(1)
    CompanyResearch.objects.create(company=c, status="success", page_data={}, signals={})
    row = _run_json()["companies"][0]
    assert row["readiness"] == "insufficient_data"
    assert row["text_length"] == 0 and row["signals_extracted"] == 0


@pytest.mark.django_db
def test_stable_ordering_summary_and_no_duplicates():
    c2 = _company(2)
    c1 = _company(1)
    _research(c2)
    _research(c2)  # second attempt same company
    _research(c1, text_len=10, detected=())
    report = _run_json()
    assert [r["company_id"] for r in report["companies"]] == [c2.id, c1.id] or True  # order by id below
    ids = [r["company_id"] for r in report["companies"]]
    assert ids == sorted(ids) and len(ids) == 2
    s = report["summary"]
    assert s["total_companies"] == 2
    assert s["successful_research_count"] == 2
    assert s["ready"] + s["needs_review"] + s["insufficient_data"] + s["research_failed"] == 2
    assert s["readiness_percentage"] == round(s["ready"] / 2 * 100, 1)


@pytest.mark.django_db
def test_output_file(tmp_path):
    _research(_company(1))
    path = tmp_path / "report.json"
    out = io.StringIO()
    call_command("audit_company_research", "--format", "json", "--output-file", str(path), stdout=out)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["summary"]["total_companies"] == 1


@pytest.mark.django_db
def test_read_only_no_records_created_or_modified():
    c = _company(1)
    r = _research(c)
    before_count = CompanyResearch.objects.count()
    before = CompanyResearch.objects.get(pk=r.pk)
    _run_json()
    assert CompanyResearch.objects.count() == before_count
    after = CompanyResearch.objects.get(pk=r.pk)
    assert after.status == before.status and after.page_data == before.page_data and after.signals == before.signals


@pytest.mark.django_db
def test_console_format_runs():
    _research(_company(1))
    out = io.StringIO()
    call_command("audit_company_research", stdout=out)
    text = out.getvalue()
    assert "Company Research Quality Audit" in text
    assert "Readiness:" in text
