"""Tests for website research foundation (mocked HTTP/DNS, no real network)."""

from __future__ import annotations

import io
from urllib import error

import pytest

from apps.companies.models import Company
from integrations.research.client import (
    BlockedURLError,
    SafeHTTPClient,
    UnsupportedContentTypeError,
    WebsiteFetchError,
    validate_public_http_url,
)
from integrations.research.parser import parse_homepage_html
from integrations.research.service import WebsiteResearchService


class FakeHTTPResponse:
    def __init__(
        self,
        *,
        body: bytes,
        status: int = 200,
        headers: dict[str, str] | None = None,
        url: str = "https://example.com/",
    ):
        self._body = io.BytesIO(body)
        self.status = status
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}
        self._url = url

    def read(self, n: int = -1) -> bytes:
        return self._body.read(n)

    def getcode(self) -> int:
        return self.status

    def geturl(self) -> str:
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    def open(self, req, timeout=None):
        self.requests.append((req, timeout))
        if not self.responses:
            raise AssertionError("No fake response configured")
        next_item = self.responses.pop(0)
        if isinstance(next_item, Exception):
            raise next_item
        return next_item


def _patch_public_dns(monkeypatch, mapping: dict[str, list[str]] | None = None):
    mapping = mapping or {}

    def fake_getaddrinfo(hostname, port, type=0):  # noqa: A002
        ips = mapping.get(hostname, ["93.184.216.34"])
        return [(None, None, None, None, (ip, port)) for ip in ips]

    monkeypatch.setattr("integrations.research.client.socket.getaddrinfo", fake_getaddrinfo)


def _patch_opener(monkeypatch, opener: FakeOpener):
    monkeypatch.setattr("integrations.research.client._NoRedirectOpener", lambda: opener)


def test_validate_public_http_url_blocks_localhost_and_private_ip(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"], "private.example": ["10.0.0.5"]})

    with pytest.raises(BlockedURLError):
        validate_public_http_url("http://localhost/test")
    with pytest.raises(BlockedURLError):
        validate_public_http_url("http://127.0.0.1/test")
    with pytest.raises(BlockedURLError):
        validate_public_http_url("http://192.168.1.10/test")
    with pytest.raises(BlockedURLError):
        validate_public_http_url("https://private.example/path")
    with pytest.raises(BlockedURLError):
        validate_public_http_url("ftp://example.com/file")

    assert validate_public_http_url("https://example.com") == "https://example.com/"


def test_safe_client_fetch_html_success(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    html = b"<html><head><title>Hello</title></head><body>Hi</body></html>"
    opener = FakeOpener([FakeHTTPResponse(body=html, url="https://example.com/")])
    _patch_opener(monkeypatch, opener)

    client = SafeHTTPClient()
    resp = client.fetch_html("https://example.com")

    assert resp.status_code == 200
    assert "Hello" in resp.text
    assert resp.final_url == "https://example.com/"
    assert len(opener.requests) == 1


def test_safe_client_timeout(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    opener = FakeOpener([TimeoutError("timed out")])
    _patch_opener(monkeypatch, opener)

    client = SafeHTTPClient()
    with pytest.raises(WebsiteFetchError) as exc:
        client.fetch_html("https://example.com")
    assert "Network error" in str(exc.value)


def test_safe_client_http_404_and_500(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})

    opener_404 = FakeOpener([error.HTTPError("https://example.com", 404, "Not Found", hdrs=None, fp=io.BytesIO(b""))])
    _patch_opener(monkeypatch, opener_404)
    client = SafeHTTPClient()
    with pytest.raises(WebsiteFetchError) as exc:
        client.fetch_html("https://example.com")
    assert "404" in str(exc.value)

    opener_500 = FakeOpener([error.HTTPError("https://example.com", 500, "Server Error", hdrs=None, fp=io.BytesIO(b""))])
    _patch_opener(monkeypatch, opener_500)
    client2 = SafeHTTPClient()
    with pytest.raises(WebsiteFetchError) as exc:
        client2.fetch_html("https://example.com")
    assert "500" in str(exc.value)


def test_safe_client_rejects_redirect_to_private_ip(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"], "127.0.0.1": ["127.0.0.1"]})
    redirect_exc = error.HTTPError(
        "https://example.com",
        302,
        "Found",
        hdrs={"Location": "http://127.0.0.1/admin"},
        fp=io.BytesIO(b""),
    )
    opener = FakeOpener([redirect_exc])
    _patch_opener(monkeypatch, opener)

    client = SafeHTTPClient()
    with pytest.raises(BlockedURLError):
        client.fetch_html("https://example.com")
    # only initial request attempted
    assert len(opener.requests) == 1


def test_safe_client_max_size_limit(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    body = b"a" * 200
    opener = FakeOpener([FakeHTTPResponse(body=body, url="https://example.com/")])
    _patch_opener(monkeypatch, opener)

    client = SafeHTTPClient(max_bytes=100)
    with pytest.raises(WebsiteFetchError) as exc:
        client.fetch_html("https://example.com")
    assert "max size" in str(exc.value).lower()


def test_safe_client_encoding_fallback(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    # Cyrillic text in cp1251 with no charset header.
    body = "<html><head><title>Тест</title></head><body>Привіт</body></html>".encode("cp1251")
    opener = FakeOpener([
        FakeHTTPResponse(body=body, headers={"Content-Type": "text/html"}, url="https://example.com/"),
    ])
    _patch_opener(monkeypatch, opener)

    client = SafeHTTPClient()
    resp = client.fetch_html("https://example.com")
    assert "Тест" in resp.text
    assert "Привіт" in resp.text


def test_safe_client_unsupported_content_type(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    opener = FakeOpener([
        FakeHTTPResponse(body=b"%PDF-1.4", headers={"Content-Type": "application/pdf"}, url="https://example.com/file.pdf"),
    ])
    _patch_opener(monkeypatch, opener)

    client = SafeHTTPClient()
    with pytest.raises(UnsupportedContentTypeError):
        client.fetch_html("https://example.com/file.pdf")


def test_safe_client_per_domain_request_limit(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    opener = FakeOpener([
        FakeHTTPResponse(body=b"<html><title>1</title></html>", url="https://example.com/"),
        FakeHTTPResponse(body=b"<html><title>2</title></html>", url="https://example.com/page"),
    ])
    _patch_opener(monkeypatch, opener)

    client = SafeHTTPClient(max_requests_per_domain=1)
    client.fetch_html("https://example.com")
    with pytest.raises(WebsiteFetchError) as exc:
        client.fetch_html("https://example.com/page")
    assert "Per-domain request limit" in str(exc.value)


def test_parse_homepage_html_extracts_fields_and_limits():
    html = """
    <html>
      <head>
        <title>  My Shop  </title>
        <meta name="description" content=" Best shop for things ">
        <link rel="canonical" href="https://example.com/home" />
        <script>var x = 'SHOULD NOT APPEAR';</script>
        <style>body { color: red; }</style>
      </head>
      <body>
        <h1>Welcome</h1>
        <h2>Deals</h2>
        <p>Visible text here.</p>
        <a href="/about">About</a>
        <a href="https://example.com/contact">Contact</a>
        <a href="https://external.com/page">External</a>
        <a href="mailto:test@example.com">Mail</a>
        <a href="javascript:alert(1)">JS</a>
      </body>
    </html>
    """
    parsed = parse_homepage_html(html, base_url="https://example.com/", max_links=10, max_text_chars=1000, max_headings=10)

    assert parsed.title == "My Shop"
    assert parsed.meta_description == "Best shop for things"
    assert parsed.canonical_url == "https://example.com/home"
    assert parsed.h1 == ["Welcome"]
    assert parsed.h2 == ["Deals"]
    assert "Visible text here." in parsed.visible_text
    assert "SHOULD NOT APPEAR" not in parsed.visible_text
    assert "https://example.com/about" in parsed.internal_links
    assert "https://example.com/contact" in parsed.internal_links
    assert "https://external.com/page" in parsed.external_links
    assert all("mailto:" not in l for l in parsed.internal_links + parsed.external_links)


def test_parse_homepage_html_missing_fields_and_link_limit():
    html = "<html><body><a href='/1'>1</a><a href='/2'>2</a><a href='/3'>3</a></body></html>"
    parsed = parse_homepage_html(html, base_url="https://example.com", max_links=2)

    assert parsed.title is None
    assert parsed.meta_description is None
    assert parsed.canonical_url is None
    assert len(parsed.internal_links) == 2


@pytest.mark.django_db
def test_research_service_success(monkeypatch):
    _patch_public_dns(monkeypatch, {"shop.ua": ["93.184.216.34"]})
    html = b"<html><head><title>Shop</title><meta name='description' content='Desc'></head><body><h1>Hi</h1></body></html>"
    opener = FakeOpener([FakeHTTPResponse(body=html, url="https://shop.ua/")])
    _patch_opener(monkeypatch, opener)

    company = Company.objects.create(name="Shop", domain="shop.ua", website="https://shop.ua")
    service = WebsiteResearchService(client=SafeHTTPClient(max_requests_per_domain=2))
    result = service.research_company(company)

    assert result.status.value == "success"
    assert result.page is not None
    assert result.page.title == "Shop"
    assert result.page.meta_description == "Desc"
    assert result.page.h1 == ["Hi"]
    assert result.error is None
    # Phase 4.2: signals are attached for successful homepage research
    assert result.signals is not None
    assert "signals" in result.signals
    assert result.signals["metadata"]["total"] > 0


@pytest.mark.django_db
def test_research_service_blocked_and_unsupported_and_failed(monkeypatch):
    _patch_public_dns(monkeypatch, {"shop.ua": ["93.184.216.34"]})
    service = WebsiteResearchService(client=SafeHTTPClient(max_requests_per_domain=2))

    company_local = Company.objects.create(name="Local", domain="localhost", website="http://localhost")
    blocked = service.research_company(company_local)
    assert blocked.status.value == "blocked"
    assert blocked.error is not None

    # Unsupported content type
    opener = FakeOpener([FakeHTTPResponse(body=b"PDF", headers={"Content-Type": "application/pdf"}, url="https://shop.ua/file.pdf")])
    _patch_opener(monkeypatch, opener)
    company_pdf = Company.objects.create(name="PDF", domain="shop.ua", website="https://shop.ua/file.pdf")
    unsupported = service.research_company(company_pdf)
    assert unsupported.status.value == "unsupported"

    # Failed HTTP (use different domain to avoid Company domain unique constraint in test setup)
    _patch_public_dns(monkeypatch, {"shop.ua": ["93.184.216.34"], "broken.ua": ["93.184.216.34"]})
    opener2 = FakeOpener([error.HTTPError("https://broken.ua", 404, "Not Found", hdrs=None, fp=io.BytesIO(b""))])
    _patch_opener(monkeypatch, opener2)
    company_404 = Company.objects.create(name="404", domain="broken.ua", website="https://broken.ua/missing")
    failed = WebsiteResearchService(client=SafeHTTPClient(max_requests_per_domain=2)).research_company(company_404)
    assert failed.status.value == "failed"
    assert failed.error is not None
    assert "404" in failed.error.message


@pytest.mark.django_db
def test_research_service_missing_website_unsupported():
    company = Company.objects.create(name="No site", domain=None, website=None)
    result = WebsiteResearchService().research_company(company)
    assert result.status.value == "unsupported"
    assert result.error is not None
    assert result.error.code == "missing_website"


def _redirect_exc(from_url: str, location: str, code: int = 302):
    return error.HTTPError(from_url, code, "Found", hdrs={"Location": location}, fp=io.BytesIO(b""))


def test_default_max_bytes_is_2mb(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    assert SafeHTTPClient().max_bytes == 2_000_000


@pytest.mark.parametrize("size,should_pass", [(99, True), (100, True), (101, False)])
def test_size_limit_below_at_and_above(monkeypatch, size: int, should_pass: bool):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    opener = FakeOpener([FakeHTTPResponse(body=b"a" * size, url="https://example.com/")])
    _patch_opener(monkeypatch, opener)
    client = SafeHTTPClient(max_bytes=100)
    if should_pass:
        resp = client.fetch_html("https://example.com")
        assert len(resp.body) == size
    else:
        with pytest.raises(WebsiteFetchError) as exc:
            client.fetch_html("https://example.com")
        assert "max size" in str(exc.value).lower()


def test_same_domain_redirect_succeeds(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    opener = FakeOpener([
        _redirect_exc("https://example.com/old", "/final"),
        FakeHTTPResponse(body=b"<html><title>Final</title></html>", url="https://example.com/final"),
    ])
    _patch_opener(monkeypatch, opener)
    client = SafeHTTPClient(max_requests_per_domain=1)
    resp = client.fetch_html("https://example.com/old")
    assert "Final" in resp.text
    assert len(opener.requests) == 2


def test_multiple_redirects_within_limit_succeed(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    opener = FakeOpener([
        _redirect_exc("https://example.com/a", "/b"),
        _redirect_exc("https://example.com/b", "/c"),
        _redirect_exc("https://example.com/c", "/d"),
        FakeHTTPResponse(body=b"<html><title>D</title></html>", url="https://example.com/d"),
    ])
    _patch_opener(monkeypatch, opener)
    client = SafeHTTPClient(max_requests_per_domain=1, max_redirects=5)
    resp = client.fetch_html("https://example.com/a")
    assert "D</title>" in resp.text
    assert len(opener.requests) == 4


def test_redirects_exceeding_max_redirects_fail(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    opener = FakeOpener([
        _redirect_exc("https://example.com/a", "/b"),
        _redirect_exc("https://example.com/b", "/c"),
        _redirect_exc("https://example.com/c", "/d"),
    ])
    _patch_opener(monkeypatch, opener)
    client = SafeHTTPClient(max_redirects=2)
    with pytest.raises(WebsiteFetchError) as exc:
        client.fetch_html("https://example.com/a")
    assert "Too many redirects" in str(exc.value)


def test_redirect_loop_rejected(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    opener = FakeOpener([
        _redirect_exc("https://example.com/a", "/b"),
        _redirect_exc("https://example.com/b", "/a"),
    ])
    _patch_opener(monkeypatch, opener)
    client = SafeHTTPClient()
    with pytest.raises(WebsiteFetchError) as exc:
        client.fetch_html("https://example.com/a")
    assert "Redirect loop" in str(exc.value)


def test_redirect_to_hostname_resolving_private_ip_blocked(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"], "evil.example": ["10.0.0.5"]})
    opener = FakeOpener([_redirect_exc("https://example.com/", "https://evil.example/")])
    _patch_opener(monkeypatch, opener)
    client = SafeHTTPClient()
    with pytest.raises(BlockedURLError):
        client.fetch_html("https://example.com/")
    assert len(opener.requests) == 1  # redirect target never fetched


def test_second_top_level_fetch_same_domain_still_blocked_after_redirects(monkeypatch):
    _patch_public_dns(monkeypatch, {"example.com": ["93.184.216.34"]})
    opener = FakeOpener([
        _redirect_exc("https://example.com/old", "/final"),
        FakeHTTPResponse(body=b"<html><title>F</title></html>", url="https://example.com/final"),
        FakeHTTPResponse(body=b"<html><title>2</title></html>", url="https://example.com/other"),
    ])
    _patch_opener(monkeypatch, opener)
    client = SafeHTTPClient(max_requests_per_domain=1)
    client.fetch_html("https://example.com/old")  # redirect hops do not consume extra allowance
    with pytest.raises(WebsiteFetchError) as exc:
        client.fetch_html("https://example.com/other")
    assert "Per-domain request limit" in str(exc.value)


def _service_for_html(monkeypatch, html: bytes, domain: str = "shop.ua"):
    _patch_public_dns(monkeypatch, {domain: ["93.184.216.34"]})
    opener = FakeOpener([FakeHTTPResponse(body=html, url=f"https://{domain}/")])
    _patch_opener(monkeypatch, opener)
    return WebsiteResearchService(client=SafeHTTPClient(max_requests_per_domain=2))


@pytest.mark.django_db
def test_empty_stub_html_is_unsupported_empty_content(monkeypatch):
    # ~518-byte style stub: only script, no visible content/metadata/links.
    html = b"<html><head><script>var x=1;</script></head><body><script>challenge()</script></body></html>"
    service = _service_for_html(monkeypatch, html)
    company = Company.objects.create(name="Stub", domain="shop.ua", website="https://shop.ua")
    result = service.research_company(company)
    assert result.status.value == "unsupported"
    assert result.error is not None and result.error.code == "empty_content"
    # diagnostic metadata preserved for persistence
    assert result.metadata["bytes_downloaded"] == len(html)
    assert result.page is not None and result.page.final_url == "https://shop.ua/"


@pytest.mark.django_db
def test_whitespace_only_text_is_empty_content(monkeypatch):
    service = _service_for_html(monkeypatch, b"<html><body>   \n\t  </body></html>")
    company = Company.objects.create(name="WS", domain="shop.ua", website="https://shop.ua")
    result = service.research_company(company)
    assert result.status.value == "unsupported"
    assert result.error is not None and result.error.code == "empty_content"


@pytest.mark.django_db
def test_text_with_zero_detected_signals_stays_success(monkeypatch):
    html = b"<html><head><title>Plain</title></head><body><p>Some plain descriptive text without shop signals.</p></body></html>"
    service = _service_for_html(monkeypatch, html)
    company = Company.objects.create(name="Plain", domain="shop.ua", website="https://shop.ua")
    result = service.research_company(company)
    assert result.status.value == "success"
    assert result.error is None


@pytest.mark.django_db
def test_title_without_visible_text_preserves_success(monkeypatch):
    html = b"<html><head><title>Only Title</title></head><body></body></html>"
    service = _service_for_html(monkeypatch, html)
    company = Company.objects.create(name="T", domain="shop.ua", website="https://shop.ua")
    result = service.research_company(company)
    assert result.status.value == "success"


@pytest.mark.django_db
def test_links_without_visible_text_preserve_success(monkeypatch):
    html = b'<html><body><a href="/catalog">Catalog</a></body></html>'
    service = _service_for_html(monkeypatch, html)
    company = Company.objects.create(name="L", domain="shop.ua", website="https://shop.ua")
    result = service.research_company(company)
    assert result.status.value == "success"


@pytest.mark.django_db
def test_empty_content_persists_as_unsupported(monkeypatch):
    from integrations.research.persistence import research_and_persist_company

    html = b"<html><head><script>x()</script></head><body></body></html>"
    service = _service_for_html(monkeypatch, html)
    company = Company.objects.create(name="StubPersist", domain="shop.ua", website="https://shop.ua")
    record = research_and_persist_company(company, service=service)
    assert record.status == "unsupported"
    assert record.error_code == "empty_content"
    assert record.final_url == "https://shop.ua/"
    assert record.metadata.get("bytes_downloaded") == len(html)
