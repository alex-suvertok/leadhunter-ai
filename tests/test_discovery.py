"""Tests for discovery categories, SerpApi client, and ingestion."""

from __future__ import annotations

import io
import json
from urllib import error

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command

from apps.companies.models import Company, CompanySource, DiscoveryCategory, normalize_domain
from integrations.discovery.service import collect_candidates, ingest_candidates
from integrations.discovery.sources.serpapi import (
    SerpApiClient,
    SerpApiConfigError,
    SerpApiRateLimitError,
    SerpApiRequestError,
)


class _FakeResponse:
    def __init__(self, payload: dict, status: int = 200):
        self._payload = payload
        self.status = status

    def read(self) -> bytes:
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def _serp_payload(links: list[dict]) -> dict:
    return {"organic_results": links}


@pytest.mark.django_db
def test_discovery_category_validation() -> None:
    cat = DiscoveryCategory(
        name="Clothing",
        slug="clothing",
        search_queries=["  інтернет-магазин одягу Україна  ", ""],
    )
    with pytest.raises(ValidationError):
        cat.full_clean()

    bad = DiscoveryCategory(name="Bad", slug="bad", search_queries="not-a-list")
    with pytest.raises(ValidationError):
        bad.full_clean()

    ok = DiscoveryCategory(name="Shoes", slug="shoes", search_queries=["  взуття  "])
    ok.save()
    assert ok.search_queries == ["взуття"]


@pytest.mark.django_db
def test_seed_discovery_categories_is_idempotent() -> None:
    out = io.StringIO()
    call_command("seed_discovery_categories", stdout=out)
    assert DiscoveryCategory.objects.count() == 10
    assert DiscoveryCategory.objects.filter(is_active=True).count() == 5
    assert DiscoveryCategory.objects.filter(is_active=False).count() == 5

    # User modification should not be overwritten.
    clothing = DiscoveryCategory.objects.get(slug="clothing")
    clothing.is_active = False
    clothing.search_queries = ["custom query"]
    clothing.save()

    call_command("seed_discovery_categories", stdout=io.StringIO())
    assert DiscoveryCategory.objects.count() == 10
    clothing.refresh_from_db()
    assert clothing.is_active is False
    assert clothing.search_queries == ["custom query"]


def test_serpapi_parses_results(monkeypatch) -> None:
    payload = _serp_payload(
        [
            {
                "position": 1,
                "title": "Shop One - Best Store",
                "link": "https://www.shop-one.example.com/catalog?utm=1",
                "displayed_link": "https://www.shop-one.example.com",
                "snippet": "Great store",
            },
            {"position": 2, "title": "No link"},
            "junk",
        ]
    )

    def fake_urlopen(req, timeout=0):
        assert "serpapi.com/search.json" in req.full_url
        assert "q=test+query" in req.full_url
        assert "gl=ua" in req.full_url
        assert "hl=uk" in req.full_url
        assert "num=10" in req.full_url
        return _FakeResponse(payload)

    monkeypatch.setattr("integrations.discovery.sources.serpapi.request.urlopen", fake_urlopen)
    client = SerpApiClient(api_key="test-key", max_retries=0)
    results = client.search("test query", num_results=10)

    assert len(results) == 1
    r = results[0]
    assert r.title == "Shop One - Best Store"
    assert r.domain == "shop-one.example.com"
    assert r.position == 1
    assert r.snippet == "Great store"
    assert r.query == "test query"


def test_serpapi_missing_api_key(monkeypatch) -> None:
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)
    client = SerpApiClient(api_key="")
    with pytest.raises(SerpApiConfigError):
        client.search("test")


def test_serpapi_rate_limit_retries_then_fails(monkeypatch) -> None:
    calls = {"n": 0}

    def fake_urlopen(req, timeout=0):
        calls["n"] += 1
        raise error.HTTPError(req.full_url, 429, "Too Many Requests", hdrs=None, fp=io.BytesIO(b"{}"))

    sleeps: list[float] = []
    monkeypatch.setattr("integrations.discovery.sources.serpapi.request.urlopen", fake_urlopen)
    monkeypatch.setattr("integrations.discovery.sources.serpapi.time.sleep", lambda s: sleeps.append(s))

    client = SerpApiClient(api_key="k", max_retries=2, backoff_seconds=0.1)
    with pytest.raises(SerpApiRateLimitError):
        client.search("q")
    assert calls["n"] == 3
    assert sleeps == [0.1, 0.2]


def test_serpapi_invalid_key_does_not_retry(monkeypatch) -> None:
    calls = {"n": 0}

    def fake_urlopen(req, timeout=0):
        calls["n"] += 1
        raise error.HTTPError(req.full_url, 401, "Unauthorized", hdrs=None, fp=io.BytesIO(b'{"error":"Invalid API key"}'))

    monkeypatch.setattr("integrations.discovery.sources.serpapi.request.urlopen", fake_urlopen)
    client = SerpApiClient(api_key="bad", max_retries=3)
    with pytest.raises(SerpApiConfigError):
        client.search("q")
    assert calls["n"] == 1


def test_serpapi_invalid_json(monkeypatch) -> None:
    class BadResponse(_FakeResponse):
        def read(self) -> bytes:
            return b"not-json"

    monkeypatch.setattr("integrations.discovery.sources.serpapi.request.urlopen", lambda req, timeout=0: BadResponse({}))
    client = SerpApiClient(api_key="k", max_retries=0)
    with pytest.raises(SerpApiRequestError):
        client.search("q")


class FakeSource:
    source_name = "fake"

    def __init__(self, responses: list[list[dict]]):
        self.responses = responses
        self.calls: list[str] = []

    def search(self, query: str, *, num_results: int = 10):
        self.calls.append(query)
        from integrations.discovery.schemas import SearchResult

        items = self.responses.pop(0) if self.responses else []
        results = []
        for i, item in enumerate(items, start=1):
            results.append(
                SearchResult(
                    title=item["title"],
                    link=item["link"],
                    domain=normalize_domain(item["link"]),
                    snippet=item.get("snippet"),
                    displayed_link=item.get("displayed_link"),
                    position=item.get("position", i),
                    query=query,
                    source=self.source_name,
                    raw=item,
                )
            )
        return results


def test_request_budget_enforcement_and_dedup() -> None:
    source = FakeSource(
        responses=[
            [
                {"title": "A", "link": "https://a.com/x"},
                {"title": "A dup", "link": "https://www.a.com/other"},
                {"title": "B", "link": "https://b.com"},
            ],
            [
                {"title": "B dup", "link": "https://b.com/shop"},
                {"title": "C", "link": "https://c.com"},
            ],
            [{"title": "D", "link": "https://d.com"}],
        ]
    )

    candidates, summary = collect_candidates(
        source=source,
        queries=["q1", "q2", "q3", "q4", "q5", "q6"],
        request_budget=2,
        max_results=50,
    )

    assert source.calls == ["q1", "q2"]
    assert summary.requests_used == 2
    assert summary.categories_searched == 2
    assert len(candidates) == 3  # a,b,c
    assert {c["domain"] for c in candidates} == {"a.com", "b.com", "c.com"}


def test_collect_stops_at_max_results() -> None:
    source = FakeSource(
        responses=[[{"title": f"S{i}", "link": f"https://s{i}.com"} for i in range(10)]]
    )
    candidates, summary = collect_candidates(source=source, queries=["q1"], request_budget=5, max_results=3)
    assert len(candidates) == 3
    assert summary.unique_domains == 3


@pytest.mark.django_db
def test_ingestion_creates_companies_and_sources_and_skips_irrelevant() -> None:
    candidates = [
        {
            "name": "Shop A",
            "website": "https://shop-a.ua/products",
            "domain": "shop-a.ua",
            "description": "desc",
            "country": "Ukraine",
            "source_url": "https://shop-a.ua/products",
            "raw_data": {"query": "q"},
        },
        {
            "name": "Shop A dup",
            "website": "https://www.shop-a.ua/other",
            "domain": "shop-a.ua",
            "description": "desc2",
            "country": "Ukraine",
            "source_url": "https://www.shop-a.ua/other",
            "raw_data": {"query": "q2"},
        },
    ]
    summary = ingest_candidates(candidates)
    assert summary.new_companies == 1
    assert summary.unique_domains == 1
    assert Company.objects.count() == 1
    company = Company.objects.get()
    assert company.domain == "shop-a.ua"
    assert company.country == "Ukraine"
    assert CompanySource.objects.filter(company=company, source_type=CompanySource.SourceType.SERPAPI).count() == 1

    # Re-ingest should not duplicate company.
    summary2 = ingest_candidates(candidates)
    assert summary2.new_companies == 0
    assert summary2.existing_companies == 1
    assert Company.objects.count() == 1


@pytest.mark.django_db
def test_dry_run_does_not_write() -> None:
    candidates = [
        {
            "name": "Dry",
            "website": "https://dry.ua",
            "domain": "dry.ua",
            "country": "Ukraine",
            "source_url": "https://dry.ua",
            "raw_data": {},
        }
    ]
    summary = ingest_candidates(candidates, dry_run=True)
    assert summary.dry_run is True
    assert summary.new_companies == 1
    assert Company.objects.count() == 0
    assert CompanySource.objects.count() == 0


@pytest.mark.django_db
def test_discover_command_dry_run_uses_mocked_source(monkeypatch) -> None:
    call_command("seed_discovery_categories")

    fake = FakeSource(
        responses=[
            [{"title": "Store 1", "link": "https://store1.ua", "snippet": "s"}],
            [{"title": "Store 2", "link": "https://store2.ua", "snippet": "s"}],
            [{"title": "Facebook", "link": "https://facebook.com/something", "snippet": "s"}],
            [{"title": "Store 3", "link": "https://store3.ua", "snippet": "s"}],
            [{"title": "Store 1 dup", "link": "https://store1.ua/catalog", "snippet": "s"}],
        ]
    )
    monkeypatch.setattr("apps.companies.management.commands.discover_companies.SerpApiClient", lambda request_budget=5: fake)

    out = io.StringIO()
    call_command("discover_companies", "--dry-run", "--max-results=50", "--request-budget=5", stdout=out)
    text = out.getvalue()

    assert "SerpApi requests used: 5 / 5" in text
    assert "Dry-run mode: no companies or sources were written." in text
    assert Company.objects.count() == 0
    assert len(fake.calls) == 5


@pytest.mark.django_db
def test_discover_command_respects_budget_and_no_real_api(monkeypatch) -> None:
    # No categories -> error before any client call
    with pytest.raises(Exception):
        call_command("discover_companies")

    call_command("seed_discovery_categories")
    called = {"count": 0}

    class CountingSource(FakeSource):
        def __init__(self):
            super().__init__(responses=[[{"title": "Only", "link": "https://only.ua"}] for _ in range(10)])

        def search(self, query: str, *, num_results: int = 10):
            called["count"] += 1
            return super().search(query, num_results=num_results)

    monkeypatch.setattr("apps.companies.management.commands.discover_companies.SerpApiClient", lambda request_budget=5: CountingSource())
    out = io.StringIO()
    call_command("discover_companies", "--dry-run", "--request-budget=1", "--max-results=50", stdout=out)
    assert called["count"] == 1


@pytest.mark.django_db
def test_discover_command_dry_run_exports_json(monkeypatch, tmp_path) -> None:
    call_command("seed_discovery_categories")

    fake = FakeSource(
        responses=[
            [{"title": "Store 1", "link": "https://store1.ua/catalog?x=1", "snippet": "s1", "displayed_link": "store1.ua"}],
            [{"title": "Store 2", "link": "https://www.store2.ua", "snippet": "s2"}],
            [{"title": "Store 3", "link": "https://store3.ua", "snippet": "s3"}],
            [{"title": "Store 4", "link": "https://store4.ua", "snippet": "s4"}],
            [{"title": "Store 5", "link": "https://store5.ua", "snippet": "s5"}],
        ]
    )
    monkeypatch.setattr("apps.companies.management.commands.discover_companies.SerpApiClient", lambda request_budget=5: fake)

    out_file = tmp_path / "discovery.json"
    out = io.StringIO()
    call_command(
        "discover_companies",
        "--dry-run",
        "--request-budget=5",
        "--max-results=50",
        f"--output-file={out_file}",
        stdout=out,
    )

    assert out_file.exists()
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["source"] == "serpapi"
    assert payload["request_budget"] == 5
    assert len(payload["queries"]) == 5
    assert payload["queries"][0]["category"] == "Clothing"
    assert payload["queries"][0]["query"] == "інтернет-магазин одягу Україна"
    assert len(payload["candidates"]) >= 1
    first = payload["candidates"][0]
    assert first["category"] == "Clothing"
    assert first["query"] == "інтернет-магазин одягу Україна"
    assert first["domain"] == "store1.ua"
    assert first["raw_data"]["query"] == "інтернет-магазин одягу Україна"
    assert first["raw_data"]["raw"]["link"] == "https://store1.ua/catalog?x=1"
    # dry-run must not write DB
    assert Company.objects.count() == 0
    assert CompanySource.objects.count() == 0


@pytest.mark.django_db
def test_import_file_ingests_without_api_calls(monkeypatch, tmp_path) -> None:
    payload = {
        "version": 1,
        "candidates": [
            {
                "name": "Imported Store",
                "website": "https://imported-store.ua/products",
                "domain": "imported-store.ua",
                "description": "Imported snippet",
                "country": "Ukraine",
                "source_url": "https://imported-store.ua/products",
                "category": "Clothing",
                "query": "інтернет-магазин одягу Україна",
                "raw_data": {
                    "provider": "serpapi",
                    "query": "інтернет-магазин одягу Україна",
                    "position": 1,
                    "title": "Imported Store",
                    "link": "https://imported-store.ua/products",
                    "displayed_link": "imported-store.ua",
                    "snippet": "Imported snippet",
                    "raw": {"title": "Imported Store", "link": "https://imported-store.ua/products"},
                },
            }
        ],
    }
    in_file = tmp_path / "import.json"
    in_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def _boom(*args, **kwargs):
        raise AssertionError("SerpApiClient should not be used during --import-file")

    monkeypatch.setattr("apps.companies.management.commands.discover_companies.SerpApiClient", _boom)

    out = io.StringIO()
    call_command("discover_companies", f"--import-file={in_file}", stdout=out)
    text = out.getvalue()

    assert "SerpApi requests used: 0 / 0" in text
    assert Company.objects.count() == 1
    company = Company.objects.get()
    assert company.domain == "imported-store.ua"
    assert company.name == "Imported Store"
    source = CompanySource.objects.get(company=company)
    assert source.source_type == CompanySource.SourceType.SERPAPI
    assert source.raw_data["category"] == "Clothing"
    assert source.raw_data["query"] == "інтернет-магазин одягу Україна"
    assert source.raw_data["raw"]["link"] == "https://imported-store.ua/products"


@pytest.mark.django_db
def test_import_file_deduplication_and_validation(monkeypatch, tmp_path) -> None:
    payload = [
        {
            "name": "Shop A",
            "website": "https://www.shop-a.ua/",
            "domain": "shop-a.ua",
            "country": "Ukraine",
            "source_url": "https://www.shop-a.ua/",
            "raw_data": {"query": "q1", "raw": {"link": "https://www.shop-a.ua/"}},
        },
        {
            "name": "Shop A duplicate",
            "website": "https://shop-a.ua/other",
            "domain": "https://shop-a.ua/other",  # normalized by ingestion logic
            "country": "Ukraine",
            "source_url": "https://shop-a.ua/other",
            "raw_data": {"query": "q2", "raw": {"link": "https://shop-a.ua/other"}},
        },
    ]
    in_file = tmp_path / "import.json"
    in_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    def _boom(*args, **kwargs):
        raise AssertionError("SerpApiClient should not be used during --import-file")

    monkeypatch.setattr("apps.companies.management.commands.discover_companies.SerpApiClient", _boom)

    call_command("discover_companies", f"--import-file={in_file}", stdout=io.StringIO())
    assert Company.objects.count() == 1
    assert Company.objects.get().domain == "shop-a.ua"

    # Re-import should not create duplicates (same validation/dedup path)
    call_command("discover_companies", f"--import-file={in_file}", stdout=io.StringIO())
    assert Company.objects.count() == 1


def test_serpapi_total_http_attempt_budget_blocks_retries(monkeypatch) -> None:
    calls = {"n": 0}

    def fake_urlopen(req, timeout=0):
        calls["n"] += 1
        raise error.HTTPError(req.full_url, 429, "Too Many Requests", hdrs=None, fp=io.BytesIO(b"{}"))

    sleeps: list[float] = []
    monkeypatch.setattr("integrations.discovery.sources.serpapi.request.urlopen", fake_urlopen)
    monkeypatch.setattr("integrations.discovery.sources.serpapi.time.sleep", lambda s: sleeps.append(s))

    client = SerpApiClient(api_key="k", max_retries=10, backoff_seconds=0.1, request_budget=5)

    # First logical search: retries are capped by TOTAL HTTP-attempt budget (5), not max_retries.
    with pytest.raises(SerpApiRateLimitError):
        client.search("q1")

    assert calls["n"] == 5
    assert len(sleeps) == 4  # no sleep before a disallowed 6th attempt

    # Budget must not reset between categories/searches in the same run.
    with pytest.raises(SerpApiRateLimitError):
        client.search("q2")

    assert calls["n"] == 5


@pytest.mark.django_db
def test_import_file_preserves_raw_data_and_adds_top_level_category_query(tmp_path) -> None:
    payload = {
        "candidates": [
            {
                "name": "Store X",
                "website": "https://store-x.ua",
                "domain": "store-x.ua",
                "country": "Ukraine",
                "source_url": "https://store-x.ua",
                "category": "Clothing",
                "query": "інтернет-магазин одягу Україна",
                "raw_data": {
                    "provider": "serpapi",
                    "position": 3,
                    "title": "Original title",
                    "link": "https://store-x.ua",
                    "displayed_link": "store-x.ua",
                    "snippet": "Original snippet",
                    "raw": {"title": "Original title", "link": "https://store-x.ua", "position": 3},
                },
            }
        ]
    }
    in_file = tmp_path / "import.json"
    in_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    call_command("discover_companies", f"--import-file={in_file}", stdout=io.StringIO())

    source = CompanySource.objects.get()
    rd = source.raw_data
    assert rd["category"] == "Clothing"
    assert rd["query"] == "інтернет-магазин одягу Україна"
    # original fields preserved
    assert rd["provider"] == "serpapi"
    assert rd["position"] == 3
    assert rd["title"] == "Original title"
    assert rd["snippet"] == "Original snippet"
    assert rd["link"] == "https://store-x.ua"
    assert rd["displayed_link"] == "store-x.ua"
    assert rd["raw"]["title"] == "Original title"


@pytest.mark.django_db
def test_import_file_does_not_overwrite_existing_raw_data_category_or_query(tmp_path) -> None:
    payload = {
        "candidates": [
            {
                "name": "Store Y",
                "website": "https://store-y.ua",
                "domain": "store-y.ua",
                "country": "Ukraine",
                "source_url": "https://store-y.ua",
                "category": "Top Level Category",
                "query": "top level query",
                "raw_data": {
                    "category": "Raw Category",
                    "query": "raw query",
                    "provider": "serpapi",
                    "title": "T",
                    "link": "https://store-y.ua",
                },
            }
        ]
    }
    in_file = tmp_path / "import.json"
    in_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    call_command("discover_companies", f"--import-file={in_file}", stdout=io.StringIO())

    rd = CompanySource.objects.get().raw_data
    assert rd["category"] == "Raw Category"
    assert rd["query"] == "raw query"
    assert rd["provider"] == "serpapi"


@pytest.mark.django_db
def test_import_file_reimport_does_not_create_extra_companysource(tmp_path) -> None:
    payload = [
        {
            "name": "Store Z",
            "website": "https://store-z.ua",
            "domain": "store-z.ua",
            "country": "Ukraine",
            "source_url": "https://store-z.ua",
            "category": "Footwear",
            "query": "інтернет-магазин взуття Україна",
            "raw_data": {"provider": "serpapi", "title": "Z", "link": "https://store-z.ua"},
        }
    ]
    in_file = tmp_path / "import.json"
    in_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    call_command("discover_companies", f"--import-file={in_file}", stdout=io.StringIO())
    call_command("discover_companies", f"--import-file={in_file}", stdout=io.StringIO())

    assert Company.objects.count() == 1
    assert CompanySource.objects.count() == 1
    rd = CompanySource.objects.get().raw_data
    assert rd["category"] == "Footwear"
    assert rd["query"] == "інтернет-магазин взуття Україна"
