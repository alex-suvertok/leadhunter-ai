"""Tests for backfill_discovery_categories management command."""

from __future__ import annotations

import io
import json

import pytest
from django.core.management import call_command

from apps.companies.models import Company, CompanySource


def _write_json(tmp_path, payload):
    p = tmp_path / "discovery_results.json"
    p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return p


@pytest.mark.django_db
def test_backfill_adds_missing_category_and_query(tmp_path) -> None:
    company = Company.objects.create(name="Ager", domain="ager.ua", website="https://ager.ua")
    source = CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.SERPAPI,
        source_url="https://ager.ua/",
        raw_data={
            "provider": "serpapi",
            "title": "Original title",
            "snippet": "Original snippet",
            "link": "https://ager.ua/",
            "position": 1,
            "raw": {"title": "Original title"},
        },
    )

    payload = {
        "candidates": [
            {
                "domain": "ager.ua",
                "category": "Clothing",
                "query": "інтернет-магазин одягу Україна",
                "source_url": "https://ager.ua/",
            }
        ]
    }
    in_file = _write_json(tmp_path, payload)

    out = io.StringIO()
    call_command("backfill_discovery_categories", f"--input-file={in_file}", stdout=out)
    text = out.getvalue()

    source.refresh_from_db()
    assert source.raw_data["category"] == "Clothing"
    assert source.raw_data["query"] == "інтернет-магазин одягу Україна"
    # other fields unchanged
    assert source.raw_data["provider"] == "serpapi"
    assert source.raw_data["title"] == "Original title"
    assert source.raw_data["snippet"] == "Original snippet"
    assert source.raw_data["link"] == "https://ager.ua/"
    assert source.raw_data["position"] == 1
    assert source.raw_data["raw"] == {"title": "Original title"}
    assert "Updated:" in text
    assert "Candidates in JSON: 1" in text


@pytest.mark.django_db
def test_backfill_dry_run_does_not_change_db(tmp_path) -> None:
    company = Company.objects.create(name="Ager", domain="ager.ua")
    source = CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.SERPAPI,
        source_url="https://ager.ua/",
        raw_data={"provider": "serpapi", "title": "T"},
    )
    before = dict(source.raw_data)

    in_file = _write_json(
        tmp_path,
        {"candidates": [{"domain": "ager.ua", "category": "Clothing", "query": "q", "source_url": "https://ager.ua/"}]},
    )

    out = io.StringIO()
    call_command("backfill_discovery_categories", f"--input-file={in_file}", "--dry-run", stdout=out)
    text = out.getvalue()

    source.refresh_from_db()
    assert source.raw_data == before
    assert "Would update: 1" in text
    assert "Dry-run mode: no records were changed." in text


@pytest.mark.django_db
def test_backfill_missing_domain_is_reported(tmp_path) -> None:
    in_file = _write_json(
        tmp_path,
        {"candidates": [{"domain": "missing.ua", "category": "Clothing", "query": "q", "source_url": "https://missing.ua"}]},
    )
    out = io.StringIO()
    call_command("backfill_discovery_categories", f"--input-file={in_file}", stdout=out)
    text = out.getvalue()
    assert "Not found: 1" in text
    assert "Updated:" not in text or "Updated: 0" in text


@pytest.mark.django_db
def test_backfill_ambiguous_companysource_is_not_changed(tmp_path) -> None:
    company = Company.objects.create(name="Shop", domain="shop.ua")
    s1 = CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.SERPAPI,
        source_url="https://shop.ua/a",
        raw_data={"provider": "serpapi", "title": "A"},
    )
    s2 = CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.SERPAPI,
        source_url="https://shop.ua/b",
        raw_data={"provider": "serpapi", "title": "B"},
    )

    in_file = _write_json(
        tmp_path,
        {"candidates": [{"domain": "shop.ua", "category": "Clothing", "query": "q", "source_url": "https://shop.ua/c"}]},
    )
    out = io.StringIO()
    call_command("backfill_discovery_categories", f"--input-file={in_file}", stdout=out)
    text = out.getvalue()

    s1.refresh_from_db()
    s2.refresh_from_db()
    assert "category" not in s1.raw_data
    assert "category" not in s2.raw_data
    assert "Ambiguous matches: 1" in text
    assert "Updated: 0" in text


@pytest.mark.django_db
def test_backfill_does_not_overwrite_existing_category_or_query(tmp_path) -> None:
    company = Company.objects.create(name="Shop", domain="shop.ua")
    source = CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.SERPAPI,
        source_url="https://shop.ua/",
        raw_data={
            "category": "Existing Category",
            "query": "existing query",
            "provider": "serpapi",
            "title": "Keep me",
        },
    )

    in_file = _write_json(
        tmp_path,
        {"candidates": [{"domain": "shop.ua", "category": "New Category", "query": "new query", "source_url": "https://shop.ua/"}]},
    )
    call_command("backfill_discovery_categories", f"--input-file={in_file}", stdout=io.StringIO())

    source.refresh_from_db()
    assert source.raw_data["category"] == "Existing Category"
    assert source.raw_data["query"] == "existing query"
    assert source.raw_data["title"] == "Keep me"


@pytest.mark.django_db
def test_backfill_preserves_other_raw_data_fields(tmp_path) -> None:
    company = Company.objects.create(name="Shop", domain="shop.ua")
    source = CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.SERPAPI,
        source_url="https://shop.ua/",
        raw_data={
            "provider": "serpapi",
            "position": 2,
            "title": "T",
            "snippet": "S",
            "link": "https://shop.ua/",
            "displayed_link": "shop.ua",
            "raw": {"nested": True},
        },
    )

    in_file = _write_json(
        tmp_path,
        {"candidates": [{"domain": "shop.ua", "category": "Cosmetics", "query": "q", "source_url": "https://shop.ua/"}]},
    )
    call_command("backfill_discovery_categories", f"--input-file={in_file}", stdout=io.StringIO())

    source.refresh_from_db()
    assert source.raw_data["category"] == "Cosmetics"
    assert source.raw_data["query"] == "q"
    assert source.raw_data["provider"] == "serpapi"
    assert source.raw_data["position"] == 2
    assert source.raw_data["title"] == "T"
    assert source.raw_data["snippet"] == "S"
    assert source.raw_data["link"] == "https://shop.ua/"
    assert source.raw_data["displayed_link"] == "shop.ua"
    assert source.raw_data["raw"] == {"nested": True}


@pytest.mark.django_db
def test_backfill_is_idempotent(tmp_path) -> None:
    company = Company.objects.create(name="Shop", domain="shop.ua")
    source = CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.SERPAPI,
        source_url="https://shop.ua/",
        raw_data={"provider": "serpapi", "title": "T"},
    )
    in_file = _write_json(
        tmp_path,
        {"candidates": [{"domain": "shop.ua", "category": "Clothing", "query": "q", "source_url": "https://shop.ua/"}]},
    )

    out1 = io.StringIO()
    call_command("backfill_discovery_categories", f"--input-file={in_file}", stdout=out1)
    out2 = io.StringIO()
    call_command("backfill_discovery_categories", f"--input-file={in_file}", stdout=out2)

    source.refresh_from_db()
    assert source.raw_data["category"] == "Clothing"
    assert source.raw_data["query"] == "q"
    assert CompanySource.objects.count() == 1
    assert "Updated: 1" in out1.getvalue()
    assert "Updated: 0" in out2.getvalue()
    assert "Skipped (already present): 1" in out2.getvalue()


@pytest.mark.django_db
def test_backfill_uses_source_url_to_disambiguate(tmp_path) -> None:
    company = Company.objects.create(name="Shop", domain="shop.ua")
    s1 = CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.SERPAPI,
        source_url="https://shop.ua/a",
        raw_data={"provider": "serpapi", "title": "A"},
    )
    s2 = CompanySource.objects.create(
        company=company,
        source_type=CompanySource.SourceType.SERPAPI,
        source_url="https://shop.ua/b",
        raw_data={"provider": "serpapi", "title": "B"},
    )

    in_file = _write_json(
        tmp_path,
        {"candidates": [{"domain": "shop.ua", "category": "Clothing", "query": "q", "source_url": "https://shop.ua/b"}]},
    )
    out = io.StringIO()
    call_command("backfill_discovery_categories", f"--input-file={in_file}", stdout=out)

    s1.refresh_from_db()
    s2.refresh_from_db()
    assert "category" not in s1.raw_data
    assert s2.raw_data["category"] == "Clothing"
    assert s2.raw_data["query"] == "q"
    assert "Ambiguous matches: 0" in out.getvalue()
