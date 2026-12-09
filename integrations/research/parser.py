"""Lightweight HTML parser for homepage research."""

from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib import parse


SKIP_TEXT_TAGS = {"script", "style", "noscript", "template", "svg", "canvas"}
BLOCK_TEXT_TAGS = {
    "p", "div", "section", "article", "header", "footer", "main", "aside",
    "li", "ul", "ol", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6",
    "table", "tr", "td", "th", "pre", "blockquote", "form", "nav",
}


@dataclass(slots=True)
class ParsedPage:
    title: str | None = None
    meta_description: str | None = None
    canonical_url: str | None = None
    h1: list[str] = field(default_factory=list)
    h2: list[str] = field(default_factory=list)
    visible_text: str = ""
    internal_links: list[str] = field(default_factory=list)
    external_links: list[str] = field(default_factory=list)


class _HomepageHTMLParser(HTMLParser):
    def __init__(self, *, base_url: str, max_links: int, max_text_chars: int) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.max_links = max_links
        self.max_text_chars = max_text_chars
        self._skip_depth = 0
        self._in_title = False
        self._in_h1 = False
        self._in_h2 = False
        self._title_parts: list[str] = []
        self._h1_parts: list[str] = []
        self._h2_parts: list[str] = []
        self._text_parts: list[str] = []
        self._text_len = 0
        self.h1: list[str] = []
        self.h2: list[str] = []
        self.links: list[str] = []
        self.meta_description: str | None = None
        self.canonical_url: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attrs_dict = {k.lower(): (v or "") for k, v in attrs}
        if tag in SKIP_TEXT_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
        elif tag == "h1":
            self._in_h1 = True
            self._h1_parts = []
        elif tag == "h2":
            self._in_h2 = True
            self._h2_parts = []
        elif tag == "meta":
            name = attrs_dict.get("name", "").lower()
            prop = attrs_dict.get("property", "").lower()
            if name == "description" or prop == "og:description":
                content = attrs_dict.get("content", "").strip()
                if content and not self.meta_description:
                    self.meta_description = content
        elif tag == "link":
            rel = attrs_dict.get("rel", "").lower()
            if "canonical" in rel.split():
                href = attrs_dict.get("href", "").strip()
                if href and not self.canonical_url:
                    self.canonical_url = href
        elif tag == "a":
            href = attrs_dict.get("href", "").strip()
            if href and len(self.links) < self.max_links:
                self.links.append(href)
        elif tag == "base":
            href = attrs_dict.get("href", "").strip()
            if href:
                self.base_url = parse.urljoin(self.base_url, href)

        if tag in BLOCK_TEXT_TAGS and self._skip_depth == 0:
            self._append_text(" ")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in SKIP_TEXT_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
            return
        if tag == "title":
            self._in_title = False
        elif tag == "h1":
            self._in_h1 = False
            text = _clean_text(" ".join(self._h1_parts))
            if text:
                self.h1.append(text)
            self._h1_parts = []
        elif tag == "h2":
            self._in_h2 = False
            text = _clean_text(" ".join(self._h2_parts))
            if text:
                self.h2.append(text)
            self._h2_parts = []
        if tag in BLOCK_TEXT_TAGS and self._skip_depth == 0:
            self._append_text(" ")

    def handle_data(self, data: str) -> None:
        if not data:
            return
        if self._in_title:
            self._title_parts.append(data)
        if self._skip_depth > 0:
            return
        if self._in_h1:
            self._h1_parts.append(data)
        if self._in_h2:
            self._h2_parts.append(data)
        self._append_text(data)

    def _append_text(self, data: str) -> None:
        if self._skip_depth > 0 or self._text_len >= self.max_text_chars:
            return
        remaining = self.max_text_chars - self._text_len
        chunk = data[:remaining]
        if chunk:
            self._text_parts.append(chunk)
            self._text_len += len(chunk)


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(value.split()).strip()
    return cleaned or None


def _normalize_link(href: str, *, base_url: str) -> str | None:
    href = (href or "").strip()
    if not href:
        return None
    lower = href.lower()
    if lower.startswith(("javascript:", "mailto:", "tel:", "data:", "#")):
        return None
    absolute = parse.urljoin(base_url, href)
    parts = parse.urlsplit(absolute)
    if parts.scheme.lower() not in {"http", "https"}:
        return None
    # Drop fragment for dedupe/noise reduction.
    return parse.urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", parts.query, ""))


def parse_homepage_html(
    html: str,
    *,
    base_url: str,
    max_text_chars: int = 10000,
    max_links: int = 100,
    max_headings: int = 20,
) -> ParsedPage:
    """Parse homepage HTML into a normalized structure."""
    parser = _HomepageHTMLParser(base_url=base_url, max_links=max_links, max_text_chars=max_text_chars)
    parser.feed(html or "")
    parser.close()

    title = _clean_text(" ".join(parser._title_parts))
    meta_description = _clean_text(parser.meta_description)
    canonical = None
    if parser.canonical_url:
        canonical = _normalize_link(parser.canonical_url, base_url=parser.base_url) or parser.canonical_url.strip()

    visible_text = _clean_text(" ".join(parser._text_parts)) or ""

    base_host = parse.urlsplit(base_url).hostname or ""
    base_host = base_host.lower().removeprefix("www.")

    internal: list[str] = []
    external: list[str] = []
    seen: set[str] = set()
    for href in parser.links:
        normalized = _normalize_link(href, base_url=parser.base_url)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        host = (parse.urlsplit(normalized).hostname or "").lower().removeprefix("www.")
        if host == base_host:
            if len(internal) < max_links:
                internal.append(normalized)
        else:
            if len(external) < max_links:
                external.append(normalized)

    return ParsedPage(
        title=title,
        meta_description=meta_description,
        canonical_url=canonical,
        h1=parser.h1[:max_headings],
        h2=parser.h2[:max_headings],
        visible_text=visible_text[:max_text_chars],
        internal_links=internal[:max_links],
        external_links=external[:max_links],
    )
