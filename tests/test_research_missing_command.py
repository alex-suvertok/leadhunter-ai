"""Tests for research_missing_companies command (Phase 6.0.2). All external calls mocked."""

from __future__ import annotations

import io
from unittest.mock import Mock

import pytest
from django.core.management import call_command

from apps.companies.models import Company, CompanyResearch
from apps.leads.models import Lead, LeadAnalysis
from integrations.research.schemas import ResearchResult, ResearchStatus


def _company(n: int) -> Company:
    return Company.objects.create(
        name=f"Co {n}", domain=f"co{n}.example.ua", website=f"https://co{n}.example.ua"
    )


def _fake_persist(status_by_id: dict[int, str], fail_ids: set[int] | None = None):
    calls: list[int] = []

    def fake(company, service=None):
        calls.append(company.id)
        if fail_ids and company.id in fail_ids:
            raise RuntimeError("boom")
        return CompanyResearch.objects.create(
            company=company,
            status=status_by_id.get(company.id, "failed"),
            requested_url=company.website,
            page_data={},
            signals={"source_url": company.website, "signals": [], "metadata": {"total": 0, "detected": 0}},
        )

    fake.calls = calls  # type: ignore[attr-defined]
    return fake


@pytest.fixture
def companies(db):
    a = _company(1)  # will get success research -> skipped
    b, c, d, e = _company(2), _company(3), _company(4), _company(5)
    CompanyResearch.objects.create(company=a, status=CompanyResearch.Status.SUCCESS, page_data={}, signals={})
    return [a, b, c, d, e]


def _run(monkeypatch, fake, *args):
    monkeypatch.setattr(
        "apps.companies.management.commands.research_missing_companies.research_and_persist_company",
        fake,
    )
    out = io.StringIO()
    call_command("research_missing_companies", *args, stdout=out)
    return out.getvalue()


def test_dry_run_no_http_no_writes(companies, monkeypatch):
    service_spy = Mock(side_effect=AssertionError("service must not be instantiated in dry-run"))
    monkeypatch.setattr(
        "apps.companies.management.commands.research_missing_companies.WebsiteResearchService", service_spy
    )
    fake = _fake_persist({})
    before = CompanyResearch.objects.count()
    out = _run(monkeypatch, fake, "--dry-run")
    assert fake.calls == []
    assert CompanyResearch.objects.count() == before
    assert "Dry-run" in out and "processed: 0" in out


def test_limit_and_order_and_skip_success(companies, monkeypatch):
    fake = _fake_persist({c.id: "success" for c in companies})
    out = _run(monkeypatch, fake, "--limit", "2", "--delay", "0")
    eligible = [c.id for c in companies[1:]]
    assert fake.calls == eligible[:2]  # deterministic ID order, AGER-like company 1 skipped
    assert "success: 2" in out


def test_statuses_counted_and_failure_does_not_stop_batch(companies, monkeypatch):
    a, b, c, d, e = companies
    fake = _fake_persist(
        {b.id: "success", c.id: "blocked", d.id: "unsupported", e.id: "failed"},
        fail_ids=set(),  # e separately below
    )
    # make d raise unexpectedly instead of returning unsupported via separate wrapper
    orig = fake

    def wrap(company, service=None):
        if company.id == e.id:
            raise RuntimeError("unexpected boom")
        return orig(company, service=service)

    out = _run(monkeypatch, wrap, "--delay", "0")
    assert "success: 1" in out
    assert "blocked: 1" in out
    assert "unsupported: 1" in out
    assert "unexpected_errors: 1" in out
    # all eligible companies were attempted despite the failure on the last one is fine;
    # verify earlier ones persisted
    assert CompanyResearch.objects.filter(company=b, status="success").exists()


def test_repeated_execution_skips_new_successes(companies, monkeypatch):
    fake = _fake_persist({c.id: "success" for c in companies})
    _run(monkeypatch, fake, "--delay", "0")
    first_calls = list(fake.calls)
    out = _run(monkeypatch, fake, "--delay", "0")
    assert fake.calls == first_calls  # second run: no new calls
    assert "selected: 0" in out


def test_delay_no_real_sleep(companies, monkeypatch):
    fake = _fake_persist({c.id: "failed" for c in companies})
    sleeps: list[float] = []
    monkeypatch.setattr(
        "apps.companies.management.commands.research_missing_companies.time.sleep",
        lambda s: sleeps.append(s),
    )
    _run(monkeypatch, fake, "--limit", "3", "--delay", "2.5")
    assert sleeps == [2.5, 2.5]  # between companies only


def test_no_leads_created(companies, monkeypatch):
    assert Lead.objects.count() == 0 and LeadAnalysis.objects.count() == 0
    fake = _fake_persist({c.id: "success" for c in companies})
    _run(monkeypatch, fake, "--delay", "0")
    assert Lead.objects.count() == 0 and LeadAnalysis.objects.count() == 0


def test_real_persistence_path_with_mocked_service(companies, monkeypatch):
    """End-to-end through real research_and_persist_company with a stub service."""
    def result_for(company):
        return ResearchResult(
            company_id=company.id,
            domain=company.domain,
            website_url=company.website,
            status=ResearchStatus.SUCCESS,
            page=None,
            signals={"source_url": company.website, "signals": [], "metadata": {"total": 0, "detected": 0, "not_detected": 0, "unknown": 0}},
        )

    class StubService:
        def research_company(self, company):
            return result_for(company)

    monkeypatch.setattr(
        "apps.companies.management.commands.research_missing_companies.WebsiteResearchService",
        lambda: StubService(),
    )
    before = CompanyResearch.objects.count()
    out = io.StringIO()
    call_command("research_missing_companies", "--delay", "0", stdout=out)
    assert CompanyResearch.objects.count() == before + 4
    assert "success: 4" in out.getvalue()

def _attempt(company: Company, status: str) -> CompanyResearch:
    return CompanyResearch.objects.create(company=company, status=status, page_data={}, signals={})


def test_default_selection_excludes_any_attempted_company(companies, monkeypatch):
    a, b, c, d, e = companies
    _attempt(b, CompanyResearch.Status.FAILED)
    _attempt(c, CompanyResearch.Status.BLOCKED)
    fake = _fake_persist({x.id: "success" for x in companies})
    out = _run(monkeypatch, fake, "--delay", "0")
    assert fake.calls == [d.id, e.id]  # a=success, b=failed, c=blocked all excluded by default
    assert "selected: 2" in out


@pytest.mark.parametrize("prior_status", ["failed", "blocked", "unsupported"])
def test_explicit_company_id_retries_non_success_statuses(companies, monkeypatch, prior_status):
    a, b, c, d, e = companies
    _attempt(b, prior_status)
    fake = _fake_persist({b.id: "success"})
    out = _run(monkeypatch, fake, "--company-id", str(b.id), "--delay", "0")
    assert fake.calls == [b.id]
    assert "success: 1" in out
    # original history preserved (append-only), new success appended
    assert CompanyResearch.objects.filter(company=b, status=prior_status).count() == 1
    assert CompanyResearch.objects.filter(company=b, status="success").count() == 1


def test_explicit_company_id_still_skips_successful(companies, monkeypatch):
    a, b, c, d, e = companies
    fake = _fake_persist({x.id: "success" for x in companies})
    out = _run(monkeypatch, fake, "--company-id", str(a.id), "--delay", "0")
    assert fake.calls == []  # success excluded at selection
    assert "selected: 0" in out


def test_dry_run_uses_default_never_attempted_selection(companies, monkeypatch):
    a, b, c, d, e = companies
    _attempt(b, CompanyResearch.Status.FAILED)
    _attempt(c, CompanyResearch.Status.UNSUPPORTED)
    fake = _fake_persist({})
    out = _run(monkeypatch, fake, "--dry-run")
    assert fake.calls == []
    assert "selected: 2" in out  # only d, e never attempted
    assert f"id={d.id}" in out and f"id={e.id}" in out
    assert f"id={b.id}" not in out

