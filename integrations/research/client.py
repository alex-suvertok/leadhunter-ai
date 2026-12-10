"""Safe HTTP client for website research.

This client is intentionally small and conservative:
- only HTTP/HTTPS
- SSRF protections (localhost/private/reserved IP blocking + DNS checks)
- redirect validation
- timeout and response-size limits
- bounded per-domain request count
"""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Iterable
from urllib import error, parse, request

DEFAULT_USER_AGENT = "LeadHunterAI/0.1 (+https://leadhunter.ai; website research)"
DEFAULT_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_BYTES = 2_000_000  # 2 MB
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_MAX_REQUESTS_PER_DOMAIN = 1


class WebsiteFetchError(RuntimeError):
    """Base fetch error."""


class BlockedURLError(WebsiteFetchError):
    """URL blocked by safety policy (SSRF/unsupported scheme/etc.)."""


class UnsupportedContentTypeError(WebsiteFetchError):
    """Non-HTML content is not supported in this phase."""


@dataclass(slots=True)
class FetchResponse:
    requested_url: str
    final_url: str
    status_code: int
    content_type: str | None
    headers: dict[str, str]
    body: bytes
    text: str
    encoding: str


class _MetaCharsetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.charset: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.charset or tag.lower() != "meta":
            return
        attrs_dict = {k.lower(): (v or "") for k, v in attrs}
        charset = attrs_dict.get("charset")
        if charset:
            self.charset = charset.strip()
            return
        http_equiv = attrs_dict.get("http-equiv", "").lower()
        if http_equiv == "content-type":
            content = attrs_dict.get("content", "")
            _, params = _parse_content_type_header(content)
            cs = params.get("charset")
            if cs:
                self.charset = cs.strip()


def _parse_content_type_header(value: str | None) -> tuple[str | None, dict[str, str]]:
    if not value:
        return None, {}
    parts = [p.strip() for p in value.split(";") if p.strip()]
    if not parts:
        return None, {}
    mime = parts[0].lower()
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" in part:
            k, v = part.split("=", 1)
            params[k.strip().lower()] = v.strip().strip('"')
    return mime, params


def _normalize_hostname(hostname: str) -> str:
    host = hostname.strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host


def _is_blocked_ip(ip: str) -> bool:
    addr = ipaddress.ip_address(ip)
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def _iter_resolved_ips(hostname: str, port: int) -> Iterable[str]:
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4]
        ip = str(sockaddr[0])
        if ip not in seen:
            seen.add(ip)
            yield ip


def validate_public_http_url(url: str) -> str:
    """Validate URL and return a normalized safe URL string.

    Blocks non-http(s), localhost, and private/reserved IP targets.
    """
    raw = (url or "").strip()
    if not raw:
        raise BlockedURLError("URL is empty.")

    parsed = parse.urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise BlockedURLError("Only HTTP/HTTPS URLs are allowed.")

    if not parsed.hostname:
        raise BlockedURLError("URL must include a hostname.")

    hostname = _normalize_hostname(parsed.hostname)
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".localhost"):
        raise BlockedURLError("Localhost URLs are not allowed.")

    # Literal IPs
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        ip = None
    if ip is not None:
        if _is_blocked_ip(str(ip)):
            raise BlockedURLError("Private/reserved IP URLs are not allowed.")
    else:
        port = parsed.port or (443 if scheme == "https" else 80)
        try:
            resolved = list(_iter_resolved_ips(hostname, port))
        except socket.gaierror as exc:
            raise WebsiteFetchError(f"DNS resolution failed for {hostname}.") from exc
        if not resolved:
            raise WebsiteFetchError(f"DNS resolution returned no addresses for {hostname}.")
        for ip_str in resolved:
            if _is_blocked_ip(ip_str):
                raise BlockedURLError("Hostname resolves to a private/reserved IP address.")

    # Normalize: drop fragment, keep query/path.
    normalized = parse.urlunsplit((scheme, parsed.netloc, parsed.path or "/", parsed.query, ""))
    return normalized


class SafeHTTPClient:
    """Minimal safe HTTP client using stdlib urllib."""

    def __init__(
        self,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_redirects: int = DEFAULT_MAX_REDIRECTS,
        max_requests_per_domain: int = DEFAULT_MAX_REQUESTS_PER_DOMAIN,
        user_agent: str = DEFAULT_USER_AGENT,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.max_requests_per_domain = max_requests_per_domain
        self.user_agent = user_agent
        self._domain_request_counts: dict[str, int] = {}

    def _check_domain_limit(self, url: str) -> str:
        hostname = _normalize_hostname(parse.urlsplit(url).hostname or "")
        count = self._domain_request_counts.get(hostname, 0)
        if count >= self.max_requests_per_domain:
            raise WebsiteFetchError(f"Per-domain request limit exceeded for {hostname}.")
        self._domain_request_counts[hostname] = count + 1
        return hostname

    def fetch_html(self, url: str) -> FetchResponse:
        current_url = validate_public_http_url(url)
        # Per-domain allowance counts one top-level fetch per domain, not each
        # redirect hop. Redirect targets are still validated (SSRF/URL checks)
        # and bounded by max_redirects + loop detection below.
        self._check_domain_limit(current_url)
        redirects = 0
        visited_urls = {current_url}

        while True:
            req = request.Request(
                current_url,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
                    "Accept-Encoding": "identity",
                },
                method="GET",
            )
            try:
                with _NoRedirectOpener().open(req, timeout=self.timeout_seconds) as resp:
                    status = getattr(resp, "status", resp.getcode())
                    headers = {k.lower(): v for k, v in resp.headers.items()}
                    content_type_header = headers.get("content-type")
                    body = self._read_limited(resp)
                    final_url = resp.geturl() or current_url
            except error.HTTPError as exc:
                # Redirect responses may arrive as HTTPError depending on opener behavior.
                if 300 <= exc.code < 400:
                    location = exc.headers.get("Location") if exc.headers else None
                    if not location:
                        raise WebsiteFetchError(f"Redirect response missing Location header (HTTP {exc.code}).") from exc
                    next_url = parse.urljoin(current_url, location)
                    redirects += 1
                    if redirects > self.max_redirects:
                        raise WebsiteFetchError("Too many redirects.") from exc
                    current_url = validate_public_http_url(next_url)
                    if current_url in visited_urls:
                        raise WebsiteFetchError("Redirect loop detected.") from exc
                    visited_urls.add(current_url)
                    continue
                raise WebsiteFetchError(f"HTTP error {exc.code} while fetching URL.") from exc
            except (error.URLError, TimeoutError, socket.timeout) as exc:
                raise WebsiteFetchError("Network error while fetching URL.") from exc

            if 300 <= int(status) < 400:
                location = headers.get("location")
                if not location:
                    raise WebsiteFetchError(f"Redirect response missing Location header (HTTP {status}).")
                redirects += 1
                if redirects > self.max_redirects:
                    raise WebsiteFetchError("Too many redirects.")
                current_url = validate_public_http_url(parse.urljoin(current_url, location))
                if current_url in visited_urls:
                    raise WebsiteFetchError("Redirect loop detected.")
                visited_urls.add(current_url)
                continue

            if int(status) >= 400:
                raise WebsiteFetchError(f"HTTP error {status} while fetching URL.")

            mime, params = _parse_content_type_header(content_type_header)
            if mime and mime not in {"text/html", "application/xhtml+xml"}:
                raise UnsupportedContentTypeError(f"Unsupported content type: {mime}")

            encoding = self._detect_encoding(body, header_charset=params.get("charset"))
            text = body.decode(encoding, errors="replace")
            return FetchResponse(
                requested_url=url,
                final_url=final_url,
                status_code=int(status),
                content_type=content_type_header,
                headers=headers,
                body=body,
                text=text,
                encoding=encoding,
            )

    def _read_limited(self, resp) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(8192)
            if not chunk:
                break
            total += len(chunk)
            if total > self.max_bytes:
                raise WebsiteFetchError(f"Response exceeded max size limit ({self.max_bytes} bytes).")
            chunks.append(chunk)
        return b"".join(chunks)

    @staticmethod
    def _detect_encoding(body: bytes, *, header_charset: str | None) -> str:
        candidates: list[str] = []
        if header_charset:
            candidates.append(header_charset)
        # Peek at meta charset in the first bytes.
        head = body[:8192].decode("ascii", errors="ignore")
        parser = _MetaCharsetParser()
        try:
            parser.feed(head)
        except Exception:
            pass
        if parser.charset:
            candidates.append(parser.charset)
        candidates.extend(["utf-8", "cp1251", "latin-1"])

        seen: set[str] = set()
        for enc in candidates:
            name = enc.strip().lower()
            if not name or name in seen:
                continue
            seen.add(name)
            try:
                body[:4096].decode(name)
                return name
            except (LookupError, UnicodeDecodeError):
                continue
        return "utf-8"


class _NoRedirectHandler(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        return None


def _NoRedirectOpener():
    return request.build_opener(_NoRedirectHandler)
