"""Tests for core models and Phase 2 API endpoints."""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from rest_framework import status
from rest_framework.test import APIClient

from apps.automation.models import AutomationRun
from apps.companies.models import Company, CompanySource, normalize_domain
from apps.leads.models import Lead, LeadAnalysis


@pytest.mark.django_db
def test_create_company() -> None:
    company = Company.objects.create(
        name="Acme Store",
        website="https://www.acme-store.com",
        domain="www.acme-store.com",
        industry="E-commerce",
        country="UA",
        description="Test company",
        employees_count=25,
    )

    assert company.id is not None
    assert company.domain == "acme-store.com"
    assert str(company) == "Acme Store"


@pytest.mark.django_db
def test_company_domain_normalization_and_deduplication() -> None:
    assert normalize_domain(" HTTPS://WWW.Example.COM/path ") == "example.com"

    Company.objects.create(name="Example", domain="https://www.example.com/shop")

    # full_clean() on save surfaces uniqueness as ValidationError; DB enforces it too.
    with pytest.raises((IntegrityError, ValidationError)):
        Company.objects.create(name="Example Duplicate", domain="example.com")


@pytest.mark.django_db
def test_company_can_have_multiple_sources() -> None:
    company = Company.objects.create(name="Multi Source Co", domain="multisource.com")

    CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.WEBSITE,
        source_url="https://multisource.com",
        raw_data={"page": "home"},
    )
    CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.DIRECTORY,
        source_url="https://directory.example.com/multi-source",
        external_id="dir-123",
        raw_data={"listing": True},
    )

    assert company.sources.count() == 2


@pytest.mark.django_db
def test_company_source_deduplication_with_external_id() -> None:
    company = Company.objects.create(name="Dedup Co", domain="dedup.com")

    CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.DIRECTORY,
        external_id="same-id",
        raw_data={"a": 1},
    )

    with pytest.raises((IntegrityError, ValidationError)):
        CompanySource.objects.create(
            company=company,
            source_type=CompanySource.SourceType.DIRECTORY,
            external_id="same-id",
            raw_data={"a": 2},
        )


@pytest.mark.django_db
def test_create_lead_for_company() -> None:
    company = Company.objects.create(name="Lead Co", domain="leadco.com")
    lead = Lead.objects.create(company=company, status=Lead.Status.NEW, score=55)

    assert lead.company == company
    assert company.lead == lead
    assert lead.score == 55


@pytest.mark.django_db
def test_prevent_duplicate_lead_for_same_company() -> None:
    company = Company.objects.create(name="Unique Lead Co", domain="uniquelead.com")
    Lead.objects.create(company=company)

    with pytest.raises((IntegrityError, ValidationError)):
        Lead.objects.create(company=company)


@pytest.mark.django_db
def test_lead_can_have_multiple_analyses() -> None:
    company = Company.objects.create(name="Analysis Co", domain="analysis.com")
    lead = Lead.objects.create(company=company)

    LeadAnalysis.objects.create(
        lead=lead,
        ai_score=70,
        deterministic_score=60,
        final_score=66,
        opportunities=["chatbot"],
        evidence={"signals": ["many support emails"]},
        reason="Potential for support automation",
        confidence=0.82,
    )
    LeadAnalysis.objects.create(
        lead=lead,
        ai_score=80,
        deterministic_score=65,
        final_score=74,
        opportunities=["chatbot", "order tracking"],
        evidence={"signals": ["faq volume"]},
        reason="Stronger automation fit",
        confidence=0.91,
    )

    assert lead.analyses.count() == 2


@pytest.mark.django_db
def test_score_validation() -> None:
    company = Company.objects.create(name="Score Co", domain="score.com")
    lead = Lead.objects.create(company=company, score=10)

    lead.score = 101
    with pytest.raises(ValidationError):
        lead.full_clean()

    analysis = LeadAnalysis(
        lead=lead,
        final_score=150,
        opportunities=[],
        evidence={},
        reason="bad score",
        confidence=0.5,
    )
    with pytest.raises(ValidationError):
        analysis.full_clean()


@pytest.mark.django_db
def test_create_automation_run() -> None:
    run = AutomationRun.objects.create(
        external_execution_id="n8n-exec-1",
        status=AutomationRun.Status.COMPLETED,
        discovered_count=10,
        qualified_count=4,
        metadata={"source": "test"},
    )

    assert run.id is not None
    assert run.status == AutomationRun.Status.COMPLETED
    assert "completed" in str(run)


@pytest.mark.django_db
def test_companies_api_list_and_detail() -> None:
    company = Company.objects.create(
        name="API Co",
        domain="apico.com",
        industry="Retail",
        country="PL",
        description="Internal description should not leak in list.",
    )
    CompanySource.objects.create(company=company, source_type=CompanySource.SourceType.MANUAL, raw_data={"k": "v"})

    client = APIClient()
    list_response = client.get("/api/v1/companies/")

    assert list_response.status_code == status.HTTP_200_OK
    payload = list_response.json()
    assert payload["count"] == 1
    item = payload["results"][0]
    assert item["name"] == "API Co"
    assert "raw_data" not in item
    assert "description" not in item  # list serializer is intentionally compact

    detail_response = client.get(f"/api/v1/companies/{company.id}/")
    assert detail_response.status_code == status.HTTP_200_OK
    detail = detail_response.json()
    assert detail["id"] == company.id
    assert detail["sources_count"] == 1
    assert detail["description"] == "Internal description should not leak in list."


@pytest.mark.django_db
def test_leads_api_list_and_detail() -> None:
    company = Company.objects.create(name="Lead API Co", domain="leadapi.com")
    lead = Lead.objects.create(company=company, status=Lead.Status.QUALIFIED, score=88, qualification_reason="Good fit")
    LeadAnalysis.objects.create(
        lead=lead,
        final_score=88,
        opportunities=["support automation"],
        evidence={"source": "site"},
        reason="Good fit",
        confidence=0.9,
    )

    client = APIClient()
    list_response = client.get("/api/v1/leads/?status=qualified")

    assert list_response.status_code == status.HTTP_200_OK
    payload = list_response.json()
    assert payload["count"] == 1
    assert payload["results"][0]["company_name"] == "Lead API Co"

    detail_response = client.get(f"/api/v1/leads/{lead.id}/")
    assert detail_response.status_code == status.HTTP_200_OK
    detail = detail_response.json()
    assert detail["company"]["name"] == "Lead API Co"
    assert detail["latest_analysis"]["final_score"] == 88
    assert len(detail["analyses"]) == 1


@pytest.mark.django_db
def test_automation_runs_api_list_and_detail() -> None:
    run = AutomationRun.objects.create(
        external_execution_id="exec-42",
        status=AutomationRun.Status.FAILED,
        discovered_count=3,
        qualified_count=0,
        error_message="Boom",
        metadata={"secret": "should-not-be-exposed"},
    )

    client = APIClient()
    list_response = client.get("/api/v1/automation/runs/")

    assert list_response.status_code == status.HTTP_200_OK
    payload = list_response.json()
    assert payload["count"] == 1
    assert payload["results"][0]["status"] == "failed"
    assert "metadata" not in payload["results"][0]

    detail_response = client.get(f"/api/v1/automation/runs/{run.id}/")
    assert detail_response.status_code == status.HTTP_200_OK
    detail = detail_response.json()
    assert detail["error_message"] == "Boom"
    assert "metadata" not in detail


@pytest.mark.django_db
def test_health_endpoint_still_works() -> None:
    client = APIClient()
    response = client.get("/api/v1/health/")
    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {"status": "ok"}
