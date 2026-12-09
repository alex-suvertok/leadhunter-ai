"""Tests for model validation, DB constraints, and domain normalization."""

from __future__ import annotations

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from apps.automation.models import AutomationRun
from apps.companies.models import Company, CompanySource, normalize_domain
from apps.leads.models import Lead, LeadAnalysis


@pytest.mark.django_db
def test_company_save_normalizes_domain_and_trims_fields() -> None:
    company = Company.objects.create(
        name="  Acme Store  ",
        website=" https://www.Acme-Store.com/path?q=1#frag ",
        domain="  HTTPS://WWW.Acme-Store.com:8443/some/path  ",
    )

    assert company.name == "Acme Store"
    assert company.domain == "acme-store.com"
    assert company.website == "https://www.Acme-Store.com/path?q=1#frag"


@pytest.mark.django_db
def test_company_save_rejects_invalid_employees_count() -> None:
    company = Company(name="Bad Co", domain="bad.com", employees_count=-1)

    with pytest.raises(ValidationError):
        company.save()


@pytest.mark.django_db
def test_normalize_domain_handles_urls_and_malformed_values() -> None:
    assert normalize_domain("  HTTPS://WWW.Example.COM:8080/a/b?x=1#y ") == "example.com"
    assert normalize_domain("example.com/path") == "example.com"
    assert normalize_domain("www.example.com.") == "example.com"
    assert normalize_domain("localhost") == "localhost"
    assert normalize_domain("not a domain") is None
    assert normalize_domain("http:///broken") is None
    assert normalize_domain("   ") is None


@pytest.mark.django_db
def test_bulk_create_requires_explicit_normalization_and_normalized_bulk_insert_works() -> None:
    # Bypasses save(), so normalization must be done explicitly.
    companies = [
        Company(name="Bulk One", domain="https://www.Bulk-One.com/path"),
        Company(name="Bulk Two", website="https://sub.two.example.com/page", domain=None),
    ]

    Company.prepare_for_bulk_create(companies)
    Company.objects.bulk_create(companies)

    saved = list(Company.objects.order_by("name").values_list("name", "domain"))
    assert saved == [("Bulk One", "bulk-one.com"), ("Bulk Two", "sub.two.example.com")]


@pytest.mark.django_db
def test_bulk_create_duplicate_normalized_domain_hits_db_constraint() -> None:
    companies = [
        Company(name="A", domain="https://www.dup.com/a"),
        Company(name="B", domain="dup.com"),
    ]
    Company.prepare_for_bulk_create(companies)

    with pytest.raises(IntegrityError):
        Company.objects.bulk_create(companies)


@pytest.mark.django_db
def test_db_constraints_reject_invalid_scores_and_negative_counters_on_bulk_create() -> None:
    company = Company.objects.create(name="Constraint Co", domain="constraint.com")
    lead = Lead.objects.create(company=company)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            LeadAnalysis.objects.bulk_create(
                [
                    LeadAnalysis(
                        lead=lead,
                        final_score=101,
                        reason="invalid",
                        opportunities=[],
                        evidence={},
                    )
                ]
            )

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AutomationRun.objects.bulk_create(
                [
                    AutomationRun(
                        status=AutomationRun.Status.PENDING,
                        discovered_count=-1,
                        qualified_count=0,
                        metadata={},
                    )
                ]
            )


@pytest.mark.django_db
def test_queryset_update_cannot_violate_critical_db_constraints() -> None:
    company = Company.objects.create(name="Update Co", domain="update.com")
    lead = Lead.objects.create(company=company, score=10)
    run = AutomationRun.objects.create(discovered_count=1, qualified_count=0)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            Lead.objects.filter(pk=lead.pk).update(score=101)

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            AutomationRun.objects.filter(pk=run.pk).update(discovered_count=-5)

    # Row values remain unchanged after failed updates.
    lead.refresh_from_db()
    run.refresh_from_db()
    assert lead.score == 10
    assert run.discovered_count == 1


@pytest.mark.django_db
def test_model_full_clean_runs_on_save_for_lead_and_run() -> None:
    company = Company.objects.create(name="Valid Co", domain="valid.com")

    lead = Lead(company=company, score=150)
    with pytest.raises(ValidationError):
        lead.save()

    run = AutomationRun(status=AutomationRun.Status.PENDING, discovered_count=-1)
    with pytest.raises(ValidationError):
        run.save()

    # Valid nullable values still work.
    ok_lead = Lead.objects.create(company=company, score=None, qualification_reason="  ")
    assert ok_lead.score is None
    assert ok_lead.qualification_reason is None


@pytest.mark.django_db
def test_relationships_and_existing_behavior_preserved() -> None:
    company = Company.objects.create(name="Rel Co", domain="rel.com")
    source = CompanySource.objects.create(company=company, source_type=CompanySource.SourceType.MANUAL, raw_data={})
    lead = Lead.objects.create(company=company)
    LeadAnalysis.objects.create(lead=lead, final_score=70, reason="ok", opportunities=[], evidence={})

    company.delete()
    assert CompanySource.objects.filter(pk=source.pk).exists() is False
    assert Lead.objects.filter(pk=lead.pk).exists() is False
    assert LeadAnalysis.objects.count() == 0
