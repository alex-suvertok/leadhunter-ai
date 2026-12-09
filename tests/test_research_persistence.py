"""Tests for Phase 4.3 website research persistence (no real HTTP)."""

from __future__ import annotations

import io
import types

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from rest_framework.test import APIClient

from django.contrib.admin.sites import AdminSite
from django.db import IntegrityError
from django.test import RequestFactory

from apps.companies.admin import CompanyResearchAdmin
from apps.companies.models import Company, CompanyResearch
from integrations.research.persistence import (
    ALLOWED_RESEARCH_METADATA_KEYS,
    persist_research_result,
    research_and_persist_company,
)
from integrations.research.schemas import (
    ResearchError,
    ResearchPage,
    ResearchResult,
    ResearchStatus,
)


def _sample_signals() -> dict:
    # Minimal but structurally valid: 29 signals with evidence on one.
    signals = []
    for i in range(29):
        signals.append(
            {
                "key": f"sig_{i}",
                "category": "test",
                "detected": i == 0,
                "confidence": "high" if i == 0 else "none",
                "status": "detected" if i == 0 else "unknown",
                "source_url": "https://shop.example.ua/",
                "evidence": ([{"kind": "text", "value": "Каталог", "source_url": "https://shop.example.ua/"}] if i == 0 else []),
            }
        )
    return {
        "source_url": "https://shop.example.ua/",
        "signals": signals,
        "metadata": {"total": 29, "detected": 1, "not_detected": 0, "unknown": 28},
    }


def _success_result(company: Company) -> ResearchResult:
    return ResearchResult(
        company_id=company.id,
        domain=company.domain,
        website_url=company.website,
        status=ResearchStatus.SUCCESS,
        page=ResearchPage(
            requested_url="https://shop.example.ua",
            final_url="https://shop.example.ua/",
            status_code=200,
            content_type="text/html; charset=utf-8",
            title="Shop",
            meta_description="Desc",
            canonical_url="https://shop.example.ua/",
            h1=["Welcome"],
            h2=["Deals"],
            visible_text="Каталог товарів. Ціна 100 грн.",
            internal_links=["https://shop.example.ua/catalog"],
            external_links=["https://t.me/shop"],
        ),
        signals=_sample_signals(),
        metadata={"encoding": "utf-8", "bytes_downloaded": 1234, "final_url": "https://shop.example.ua/"},
    )


@pytest.mark.django_db
def test_company_can_have_multiple_research_records() -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua")
    persist_research_result(_success_result(company))
    persist_research_result(_success_result(company))
    assert CompanyResearch.objects.filter(company=company).count() == 2


@pytest.mark.django_db
def test_research_status_and_nullable_fields() -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua")
    rec = CompanyResearch.objects.create(company=company, status=CompanyResearch.Status.FAILED)
    assert rec.started_at is None
    assert rec.completed_at is None
    assert rec.duration_ms is None
    assert rec.error_code is None
    assert rec.page_data == {}
    assert rec.signals == {}

    bad = CompanyResearch(company=company, status="nope")
    with pytest.raises(ValidationError):
        bad.full_clean()


@pytest.mark.django_db
def test_persist_success_result_preserves_page_signals_and_evidence() -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua")
    result = _success_result(company)
    rec = persist_research_result(result, duration_ms=321)

    assert rec.status == CompanyResearch.Status.SUCCESS
    assert rec.requested_url == "https://shop.example.ua"
    assert rec.final_url == "https://shop.example.ua/"
    assert rec.duration_ms == 321
    assert rec.page_data["title"] == "Shop"
    assert rec.page_data["h1"] == ["Welcome"]
    assert rec.page_data["internal_links"] == ["https://shop.example.ua/catalog"]
    assert rec.signals["metadata"]["total"] == 29
    assert rec.signals["signals"][0]["evidence"][0]["source_url"] == "https://shop.example.ua/"
    assert rec.error_code is None
    assert rec.metadata["encoding"] == "utf-8"


@pytest.mark.django_db
def test_persist_failed_blocked_unsupported_results() -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua")

    failed = ResearchResult(
        company_id=company.id, domain=company.domain, website_url=company.website,
        status=ResearchStatus.FAILED, error=ResearchError(code="fetch_failed", message="HTTP error 500 while fetching URL."),
    )
    blocked = ResearchResult(
        company_id=company.id, domain=company.domain, website_url="http://localhost",
        status=ResearchStatus.BLOCKED, error=ResearchError(code="blocked_url", message="Localhost URLs are not allowed."),
    )
    unsupported = ResearchResult(
        company_id=company.id, domain=company.domain, website_url=company.website,
        status=ResearchStatus.UNSUPPORTED, error=ResearchError(code="unsupported_content_type", message="Unsupported content type: application/pdf"),
    )

    r1 = persist_research_result(failed)
    r2 = persist_research_result(blocked)
    r3 = persist_research_result(unsupported)

    assert r1.status == "failed"
    assert r1.error_code == "fetch_failed"
    assert "500" in (r1.error_message or "")
    assert r1.page_data == {}
    assert r1.signals["signals"] == []
    assert r2.status == "blocked" and r2.error_code == "blocked_url"
    assert r3.status == "unsupported" and r3.error_code == "unsupported_content_type"


@pytest.mark.django_db
def test_second_persisted_run_does_not_overwrite_first() -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua")
    first = ResearchResult(
        company_id=company.id, domain=company.domain, website_url=company.website,
        status=ResearchStatus.FAILED, error=ResearchError(code="fetch_failed", message="timeout"),
    )
    second = _success_result(company)

    rec1 = persist_research_result(first)
    rec2 = persist_research_result(second)

    assert rec1.id != rec2.id
    rec1.refresh_from_db()
    assert rec1.status == "failed"
    assert rec2.status == "success"
    assert CompanyResearch.objects.filter(company=company).count() == 2


@pytest.mark.django_db
def test_research_and_persist_company_uses_service(monkeypatch) -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua")
    result = _success_result(company)

    class FakeService:
        def research_company(self, c):  # noqa: ANN001
            assert c.id == company.id
            return result

    rec = research_and_persist_company(company, service=FakeService())
    assert rec.company_id == company.id
    assert rec.status == "success"
    assert rec.started_at is not None
    assert rec.completed_at is not None
    assert rec.duration_ms is not None


@pytest.mark.django_db
def test_company_research_history_api_and_detail() -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua")
    other = Company.objects.create(name="Other", domain="other.ua", website="https://other.ua")
    persist_research_result(_success_result(company))
    persist_research_result(_success_result(company))
    persist_research_result(_success_result(other))

    client = APIClient()
    resp = client.get(f"/api/v1/companies/{company.id}/research/")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["count"] == 2
    assert all(item["company"] == company.id for item in payload["results"])
    assert "signals" not in payload["results"][0]  # list is compact

    detail_id = payload["results"][0]["id"]
    detail = client.get(f"/api/v1/research/{detail_id}/")
    assert detail.status_code == 200
    body = detail.json()
    assert body["company"] == company.id
    assert body["page_data"]["title"] == "Shop"
    assert body["signals"]["metadata"]["total"] == 29


@pytest.mark.django_db
def test_research_detail_404_and_existing_endpoints_unchanged() -> None:
    client = APIClient()
    assert client.get("/api/v1/research/999999/").status_code == 404
    assert client.get("/api/v1/health/").status_code == 200


@pytest.mark.django_db
def test_management_command_research_company_persists(monkeypatch) -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua")
    result = _success_result(company)

    class FakeService:
        def __init__(self, *args, **kwargs):
            pass
        def research_company(self, c):  # noqa: ANN001
            return result

    monkeypatch.setattr("apps.companies.management.commands.research_company.WebsiteResearchService", FakeService)
    monkeypatch.setattr("integrations.research.persistence.WebsiteResearchService", FakeService)

    out = io.StringIO()
    call_command("research_company", f"--company-id={company.id}", stdout=out)
    text = out.getvalue()

    assert CompanyResearch.objects.filter(company=company).count() == 1
    rec = CompanyResearch.objects.get(company=company)
    assert rec.status == "success"
    assert "Research completed and persisted." in text
    assert "Signals: 1/29 detected" in text


@pytest.mark.django_db
def test_management_command_research_company_dry_run_and_unknown_id(monkeypatch) -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua")
    result = _success_result(company)

    class FakeService:
        def __init__(self, *args, **kwargs):
            pass
        def research_company(self, c):  # noqa: ANN001
            return result

    monkeypatch.setattr("apps.companies.management.commands.research_company.WebsiteResearchService", FakeService)

    out = io.StringIO()
    call_command("research_company", f"--company-id={company.id}", "--dry-run", stdout=out)
    assert CompanyResearch.objects.count() == 0
    assert "Dry-run enabled" in out.getvalue()

    with pytest.raises(Exception) as exc:
        call_command("research_company", "--company-id=999999")
    assert "does not exist" in str(exc.value)


@pytest.mark.django_db
def test_company_research_status_db_check_constraint_rejects_invalid_value() -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua")
    # Bypass model validation/save() to verify PostgreSQL-level constraint.
    with pytest.raises(IntegrityError):
        CompanyResearch.objects.bulk_create([CompanyResearch(company=company, status="invalid")])


@pytest.mark.django_db
def test_company_research_status_constraint_allows_valid_values() -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua")
    for status in ["success", "failed", "blocked", "unsupported"]:
        rec = CompanyResearch.objects.create(company=company, status=status)
        assert rec.status == status


@pytest.mark.django_db
def test_persist_metadata_allowlist_keeps_only_allowed_non_sensitive_fields() -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua")
    result = _success_result(company)
    result.metadata = {
        "encoding": "utf-8",
        "bytes_downloaded": 1234,
        "final_url": "https://shop.example.ua/",
        "content_type": "text/html",  # not produced today -> should be dropped
        "redirect_count": 1,            # not produced today -> should be dropped
        "authorization": "Bearer secret",
        "api_key": "secret",
        "cookie": "sid=abc",
        "headers": {"Authorization": "secret"},
    }
    rec = persist_research_result(
        result,
        metadata={"token": "x", "encoding": "cp1251", "final_url": "https://shop.example.ua/final"},
    )

    assert rec.metadata == {
        "encoding": "cp1251",
        "bytes_downloaded": 1234,
        "final_url": "https://shop.example.ua/final",
    }
    assert ALLOWED_RESEARCH_METADATA_KEYS == {"encoding", "bytes_downloaded", "final_url"}


@pytest.mark.django_db
def test_company_research_admin_is_strictly_immutable() -> None:
    company = Company.objects.create(name="Shop", domain="shop.example.ua")
    rec = CompanyResearch.objects.create(company=company, status=CompanyResearch.Status.SUCCESS)

    admin_obj = CompanyResearchAdmin(CompanyResearch, AdminSite())
    rf = RequestFactory()
    request = rf.get("/admin/companies/companyresearch/")
    request.user = types.SimpleNamespace(is_active=True, is_staff=True, is_superuser=True, has_perm=lambda *a, **k: True)

    assert admin_obj.has_add_permission(request) is False
    assert admin_obj.has_change_permission(request, rec) is False
    assert admin_obj.has_delete_permission(request, rec) is False
    # Detail page remains accessible for staff/superuser (view permission not disabled).
    assert admin_obj.has_view_permission(request, rec) is True
    # All model fields are readonly in admin form.
    readonly = set(admin_obj.readonly_fields)
    assert {"company", "status", "page_data", "signals", "metadata", "error_code", "error_message", "created_at"}.issubset(readonly)
