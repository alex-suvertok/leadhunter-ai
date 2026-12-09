"""Deterministic business-signal extraction from a researched homepage.

This module uses only data already present in ResearchPage (no extra HTTP calls,
no LLM, no external APIs).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Iterable
from urllib.parse import urlsplit

from .schemas import ResearchPage


class SignalStatus(StrEnum):
    DETECTED = "detected"
    NOT_DETECTED = "not_detected"
    UNKNOWN = "unknown"


class SignalConfidence(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class SignalEvidence:
    kind: str  # text|url|title|meta|heading
    value: str
    source_url: str | None


@dataclass(slots=True)
class SignalResult:
    key: str
    category: str
    detected: bool
    confidence: SignalConfidence
    evidence: list[SignalEvidence] = field(default_factory=list)
    source_url: str | None = None
    status: SignalStatus = SignalStatus.NOT_DETECTED

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "category": self.category,
            "detected": self.detected,
            "confidence": self.confidence.value,
            "evidence": [
                {"kind": e.kind, "value": e.value, "source_url": e.source_url}
                for e in self.evidence
            ],
            "source_url": self.source_url,
            "status": self.status.value,
        }


@dataclass(slots=True)
class SignalsReport:
    source_url: str | None
    signals: list[SignalResult]
    metadata: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "source_url": self.source_url,
            "signals": [s.to_dict() for s in self.signals],
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True, slots=True)
class _Pattern:
    kind: str  # text|url
    pattern: str
    weight: int = 1
    label: str | None = None


@dataclass(frozen=True, slots=True)
class _SignalSpec:
    key: str
    category: str
    text_patterns: tuple[_Pattern, ...] = ()
    url_patterns: tuple[_Pattern, ...] = ()
    # If True, absence on homepage is reported as not_detected; otherwise unknown.
    homepage_observable: bool = False
    min_score_detected: int = 2
    max_evidence: int = 3


def _normalize_text(value: str | None) -> str:
    if not value:
        return ""
    text = value.lower().replace("ё", "е")
    text = (
        text.replace("’", "'")
        .replace("`", "'")
        .replace("«", " ")
        .replace("»", " ")
        .replace("“", " ")
        .replace("”", " ")
    )
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _safe_source_url(page: ResearchPage) -> str | None:
    return page.final_url or page.requested_url or page.canonical_url


def _clip(value: str, limit: int = 160) -> str:
    value = re.sub(r"\s+", " ", (value or "")).strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _iter_text_sources(page: ResearchPage) -> list[tuple[str, str]]:
    sources: list[tuple[str, str]] = []
    if page.title:
        sources.append(("title", page.title))
    if page.meta_description:
        sources.append(("meta", page.meta_description))
    for h in page.h1:
        if h:
            sources.append(("heading", h))
    for h in page.h2:
        if h:
            sources.append(("heading", h))
    if page.visible_text:
        sources.append(("text", page.visible_text))
    return sources


def _iter_url_sources(page: ResearchPage) -> list[str]:
    # Preserve order, dedupe.
    seen: set[str] = set()
    out: list[str] = []
    for url in [*page.internal_links, *page.external_links]:
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(url)
    return out


def _text_contains(haystack: str, needle: str) -> bool:
    # phrase/keyword match with simple boundaries for short tokens where useful
    n = _normalize_text(needle)
    if not n:
        return False
    # Use simple substring for multi-word / cyrillic phrases; boundary for latin tokens.
    if re.fullmatch(r"[a-z0-9_+-]+", n):
        return re.search(rf"(?<![a-z0-9]){re.escape(n)}(?![a-z0-9])", haystack) is not None
    return n in haystack


def _url_contains(url: str, needle: str) -> bool:
    n = needle.lower().strip()
    if not n:
        return False
    return n in url.lower()


def _extract_evidence_snippet(text: str, needle: str, *, radius: int = 50) -> str | None:
    n = _normalize_text(needle)
    hay = _normalize_text(text)
    idx = hay.find(n)
    if idx < 0:
        # fallback: try raw lowercase search for latin tokens in original-ish text
        raw = text or ""
        low = raw.lower()
        idx2 = low.find(needle.lower())
        if idx2 < 0:
            return _clip(text, 120) if text else None
        start = max(0, idx2 - radius)
        end = min(len(raw), idx2 + len(needle) + radius)
        return _clip(raw[start:end])
    raw = text
    # approximate by searching normalized token in lowercased raw text may fail; use clipped raw.
    # Prefer a compact original snippet containing the keyword case-insensitively.
    low = raw.lower()
    n_raw = needle.lower()
    idx2 = low.find(n_raw)
    if idx2 >= 0:
        start = max(0, idx2 - radius)
        end = min(len(raw), idx2 + len(n_raw) + radius)
        return _clip(raw[start:end])
    return _clip(raw)


def _score_to_confidence(score: int, *, detected: bool) -> SignalConfidence:
    if not detected:
        return SignalConfidence.NONE
    if score >= 5:
        return SignalConfidence.HIGH
    if score >= 3:
        return SignalConfidence.MEDIUM
    return SignalConfidence.LOW


_GENERIC_NAV_SEGMENTS = {
    "about", "about-us", "pro-nas", "o-nas", "company", "contacts", "contact", "kontakty", "contact-us",
    "delivery", "dostavka", "shipping", "payment", "oplata", "pay", "return", "returns", "povernen", "vozvrat",
    "faq", "blog", "news", "novyny", "privacy", "policy", "terms", "oferta", "offer", "warranty", "garantia",
    "guarantee", "login", "register", "signup", "account", "cart", "basket", "checkout", "wishlist",
    "search", "sitemap", "home", "index", "ua", "uk", "ru", "en",
}

_CATEGORY_PATH_KEYWORDS = (
    "/category/", "/categories/", "/collection/", "/collections/", "/catalog/", "/katalog/", "/shop/",
    "/product-category/", "/goods/", "/tovary/",
)
_CATEGORY_PATH_PREFIXES = (
    "/catalog", "/katalog", "/shop", "/collections", "/collection", "/categories", "/category",
    "/product-category", "/goods", "/tovary",
)
_CATEGORY_PATH_SEGMENT_HINTS = {
    "women", "woman", "men", "man", "kids", "children", "girl", "girls", "boy", "boys",
    "zhinky", "zhinkam", "zhinoch", "zhinocha", "cholovik", "cholovikam", "cholovich", "cholovicha",
    "dityam", "dytiach", "dets", "dlya-zhenshin", "dlya-muzhchin", "odezhda", "odyag", "obuv", "vzuttya",
    "aksessuary", "accessories", "new", "sale",
}
_GENERIC_NAV_TEXT = {
    "про нас", "о нас", "about", "контакти", "контакты", "contacts", "доставка", "delivery", "оплата", "payment",
    "повернення", "возврат", "returns", "блог", "blog", "новини", "новости", "news", "faq", "оферта", "договір",
    "privacy", "policy", "terms", "вхід", "войти", "login", "реєстрація", "регистрация", "register",
    "кошик", "корзина", "cart", "пошук", "поиск", "search",
}
_STORE_TEXT_PATTERNS = (
    "інтернет-магазин", "интернет-магазин", "інтернет магазин", "интернет магазин",
    "online store", "internet shop", "e-shop", "eshop", "web shop",
)


def _url_path_parts(url: str) -> list[str]:
    path = urlsplit(url).path or "/"
    parts = [p for p in path.lower().split("/") if p]
    return parts


def _is_generic_nav_url(url: str) -> bool:
    parts = _url_path_parts(url)
    if not parts:
        return True
    # ignore locale-only home links
    if len(parts) == 1 and parts[0] in {"ua", "uk", "ru", "en", "home", "index"}:
        return True
    last = parts[-1]
    if last in _GENERIC_NAV_SEGMENTS:
        return True
    # also generic if whole path is a known generic page
    return any(p in {"about-us", "contact-us", "privacy-policy", "return-policy"} for p in parts)


def _is_category_like_url(url: str) -> bool:
    low = url.lower()
    path = urlsplit(low).path or "/"
    if any(k in low for k in _CATEGORY_PATH_KEYWORDS):
        return not _is_generic_nav_url(url)
    # Also treat listing roots like /catalog, /shop, /katalog as category/catalog-like.
    if any(path == p or path.startswith(p + "/") for p in _CATEGORY_PATH_PREFIXES):
        return not _is_generic_nav_url(url)
    parts = _url_path_parts(url)
    if not parts or _is_generic_nav_url(url):
        return False
    # locale + section + category slug (e.g. /uk/women/zhenskie-bluzy/)
    # Require at least 2 meaningful segments and one category/section hint.
    meaningful = [p for p in parts if p not in {"ua", "uk", "ru", "en"}]
    if len(meaningful) < 2:
        return False
    has_hint = any(any(h in seg for h in _CATEGORY_PATH_SEGMENT_HINTS) for seg in meaningful)
    if not has_hint:
        return False
    # Avoid generic nav-only sections
    if all(seg in _GENERIC_NAV_SEGMENTS for seg in meaningful):
        return False
    return True


def _collect_category_link_evidence(page: ResearchPage, *, max_evidence: int = 3) -> list[SignalEvidence]:
    evidence: list[SignalEvidence] = []
    seen: set[str] = set()
    for url in page.internal_links:
        if not _is_category_like_url(url):
            continue
        # exclude obvious product detail links
        low = url.lower()
        if "/product/" in low or re.search(r"/p/\d+", low):
            continue
        if url in seen:
            continue
        seen.add(url)
        evidence.append(SignalEvidence(kind="url", value=_clip(url), source_url=url))
        if len(evidence) >= max_evidence:
            break
    return evidence


def _has_store_wording(page: ResearchPage) -> SignalEvidence | None:
    for kind, text in _iter_text_sources(page):
        hay = _normalize_text(text)
        for pat in _STORE_TEXT_PATTERNS:
            if _text_contains(hay, pat):
                snippet = _extract_evidence_snippet(text, pat) or _clip(text, 120)
                return SignalEvidence(kind=kind, value=snippet, source_url=_safe_source_url(page))
    return None


def _has_price_evidence(page: ResearchPage) -> SignalEvidence | None:
    source_url = _safe_source_url(page)
    # Prefer title/meta/heading for compact, high-signal evidence.
    for kind, text in _iter_text_sources(page):
        if kind not in {"title", "meta", "heading"}:
            continue
        hay = _normalize_text(text)
        if re.search(r"(₴|\bгрн\b|\buah\b|\bprice\b|ціна|цена)", hay):
            return SignalEvidence(kind=kind, value=_clip(text, 120), source_url=source_url)
    # Fallback: visible text, but require currency/price marker (avoid random numbers).
    visible = _normalize_text(page.visible_text)
    if re.search(r"(₴|\bгрн\b|\buah\b)", visible):
        # extract a short snippet around currency marker
        for marker in ["грн", "uah", "₴"]:
            snippet = _extract_evidence_snippet(page.visible_text, marker)
            if snippet:
                return SignalEvidence(kind="text", value=snippet, source_url=source_url)
    return None


def _has_cart_or_add_to_cart_evidence(page: ResearchPage) -> SignalEvidence | None:
    source_url = _safe_source_url(page)
    for url in _iter_url_sources(page):
        low = url.lower()
        if any(x in low for x in ("/cart", "/basket", "/koshyk", "/korzina")):
            return SignalEvidence(kind="url", value=_clip(url), source_url=url)
    for kind, text in _iter_text_sources(page):
        hay = _normalize_text(text)
        for pat in ("додати в кошик", "add to cart", "добавить в корзину", "кошик", "корзина"):
            if _text_contains(hay, pat):
                snippet = _extract_evidence_snippet(text, pat) or _clip(text, 120)
                return SignalEvidence(kind=kind, value=snippet, source_url=source_url)
    return None


def _evaluate_category_links_signal(page: ResearchPage, *, max_evidence: int = 3) -> SignalResult:
    source_url = _safe_source_url(page)
    evidence = _collect_category_link_evidence(page, max_evidence=max_evidence)
    distinct = len({e.value.lower() for e in evidence})
    # require multiple distinct category-like links to avoid one-off false positive
    detected = distinct >= 2
    if detected:
        confidence = SignalConfidence.HIGH if distinct >= 4 else SignalConfidence.MEDIUM
        status = SignalStatus.DETECTED
    else:
        evidence = []
        confidence = SignalConfidence.NONE
        status = SignalStatus.NOT_DETECTED  # homepage links were inspected
    return SignalResult(
        key="ecom_category_links",
        category="ecommerce",
        detected=detected,
        confidence=confidence,
        evidence=evidence,
        source_url=source_url,
        status=status,
    )


def _evaluate_product_catalog_signal(page: ResearchPage, *, max_evidence: int = 3) -> SignalResult:
    source_url = _safe_source_url(page)
    evidence: list[SignalEvidence] = []
    seen: set[str] = set()

    def add(ev: SignalEvidence | None) -> None:
        if not ev:
            return
        k = (ev.kind, ev.value.lower())
        if k in seen or len(evidence) >= max_evidence:
            return
        seen.add(k)
        evidence.append(ev)

    category_evidence = _collect_category_link_evidence(page, max_evidence=2)
    store_ev = _has_store_wording(page)
    price_ev = _has_price_evidence(page)
    cart_ev = _has_cart_or_add_to_cart_evidence(page)

    # Product-page URL evidence (independent strong signal)
    product_url_ev = None
    for url in _iter_url_sources(page):
        low = url.lower()
        if "/product/" in low or re.search(r"/p/\d+", low):
            product_url_ev = SignalEvidence(kind="url", value=_clip(url), source_url=url)
            break

    score = 0
    reasons = 0
    if product_url_ev:
        score += 4
        reasons += 1
        add(product_url_ev)
    if len(category_evidence) >= 2:
        score += 3
        reasons += 1
        for ev in category_evidence[:2]:
            add(ev)
    elif len(category_evidence) == 1:
        score += 1
        add(category_evidence[0])
    if store_ev:
        score += 2
        reasons += 1
        add(store_ev)
    if price_ev:
        score += 2
        reasons += 1
        add(price_ev)
    if cart_ev:
        score += 2
        reasons += 1
        add(cart_ev)

    # Detection requires multiple independent evidence types.
    # Avoid single weak clue (e.g. generic "catalog" word alone).
    is_detected = bool(
        (product_url_ev is not None and (store_ev or price_ev or cart_ev or len(category_evidence) >= 1))
        or (len(category_evidence) >= 2 and (store_ev or price_ev or cart_ev))
        or (len(category_evidence) >= 1 and cart_ev is not None and (price_ev is not None or store_ev is not None))
        or (store_ev is not None and cart_ev is not None)
        or (store_ev is not None and price_ev is not None and len(category_evidence) >= 1)
    )
    if is_detected:
        confidence = SignalConfidence.HIGH if score >= 6 else SignalConfidence.MEDIUM if score >= 4 else SignalConfidence.LOW
        status = SignalStatus.DETECTED
    else:
        evidence = []
        confidence = SignalConfidence.NONE
        status = SignalStatus.NOT_DETECTED  # homepage was inspected; absence of evidence only
    return SignalResult(
        key="ecom_product_catalog",
        category="ecommerce",
        detected=is_detected,
        confidence=confidence,
        evidence=evidence,
        source_url=source_url,
        status=status,
    )


def _evaluate_spec(spec: _SignalSpec, page: ResearchPage) -> SignalResult:
    source_url = _safe_source_url(page)
    evidence: list[SignalEvidence] = []
    score = 0
    seen_evidence: set[tuple[str, str]] = set()

    def add_evidence(kind: str, value: str, ev_source: str | None = source_url) -> None:
        nonlocal score
        val = _clip(value)
        key = (kind, val.lower())
        if not val or key in seen_evidence:
            return
        if len(evidence) >= spec.max_evidence:
            return
        seen_evidence.add(key)
        evidence.append(SignalEvidence(kind=kind, value=val, source_url=ev_source))

    # URL patterns (usually stronger/more precise)
    urls = _iter_url_sources(page)
    for pattern in spec.url_patterns:
        for url in urls:
            if _url_contains(url, pattern.pattern):
                score += pattern.weight
                add_evidence("url", url, ev_source=url)
                break  # one evidence per pattern is enough

    # Text patterns
    for kind, text in _iter_text_sources(page):
        hay = _normalize_text(text)
        if not hay:
            continue
        for pattern in spec.text_patterns:
            if _text_contains(hay, pattern.pattern):
                score += pattern.weight
                snippet = _extract_evidence_snippet(text, pattern.pattern) or _clip(text, 120)
                add_evidence(kind, snippet, ev_source=source_url)

    detected = score >= spec.min_score_detected and len(evidence) > 0
    if detected:
        status = SignalStatus.DETECTED
    else:
        status = SignalStatus.NOT_DETECTED if spec.homepage_observable else SignalStatus.UNKNOWN
        # keep any weak evidence out of "detected" result to avoid false positives,
        # but preserve as context? No - only return evidence when detected to avoid confusion.
        if not detected:
            evidence = []
            score = 0

    confidence = _score_to_confidence(score, detected=detected)
    result_source = source_url if detected else source_url
    return SignalResult(
        key=spec.key,
        category=spec.category,
        detected=detected,
        confidence=confidence,
        evidence=evidence,
        source_url=result_source,
        status=status,
    )


# Signal specs. Patterns are intentionally conservative to reduce false positives.
SIGNAL_SPECS: tuple[_SignalSpec, ...] = (
    # E-commerce
    _SignalSpec(
        key="ecom_product_catalog",
        category="ecommerce",
        homepage_observable=True,
        url_patterns=(
            _Pattern("url", "/catalog", 3),
            _Pattern("url", "/category", 2),
            _Pattern("url", "/shop", 2),
            _Pattern("url", "/collections", 2),
            _Pattern("url", "/katalog", 2),
            _Pattern("url", "/products", 2),
        ),
        text_patterns=(
            _Pattern("text", "каталог", 2),
            _Pattern("text", "каталог товар", 3),
            _Pattern("text", "категорії", 2),
            _Pattern("text", "категории", 2),
            _Pattern("text", "shop now", 2),
            _Pattern("text", "all products", 2),
        ),
    ),
    _SignalSpec(
        key="ecom_category_links",
        category="ecommerce",
        homepage_observable=True,
        url_patterns=(
            _Pattern("url", "/category/", 3),
            _Pattern("url", "/collections/", 3),
            _Pattern("url", "/c/", 1),
        ),
        text_patterns=(
            _Pattern("text", "категорії", 2),
            _Pattern("text", "категории", 2),
            _Pattern("text", "categories", 2),
        ),
        min_score_detected=2,
    ),
    _SignalSpec(
        key="ecom_cart",
        category="ecommerce",
        homepage_observable=True,
        url_patterns=(
            _Pattern("url", "/cart", 3),
            _Pattern("url", "/basket", 3),
            _Pattern("url", "/korzina", 3),
            _Pattern("url", "/koshyk", 3),
        ),
        text_patterns=(
            _Pattern("text", "кошик", 2),
            _Pattern("text", "корзина", 2),
            _Pattern("text", "add to cart", 3),
            _Pattern("text", "додати в кошик", 3),
            _Pattern("text", "добавить в корзину", 3),
        ),
    ),
    _SignalSpec(
        key="ecom_checkout",
        category="ecommerce",
        homepage_observable=False,  # often on deeper pages
        url_patterns=(
            _Pattern("url", "/checkout", 4),
            _Pattern("url", "/oformlennya", 3),
            _Pattern("url", "/oformlenie", 3),
        ),
        text_patterns=(
            _Pattern("text", "оформити замовлення", 3),
            _Pattern("text", "оформить заказ", 3),
            _Pattern("text", "checkout", 2),
        ),
    ),
    _SignalSpec(
        key="ecom_product_pages",
        category="ecommerce",
        homepage_observable=False,
        url_patterns=(
            _Pattern("url", "/product/", 4),
            _Pattern("url", "/products/", 2),
            _Pattern("url", "/p/", 1),
        ),
        text_patterns=(
            _Pattern("text", "артикул", 2),
            _Pattern("text", "sku", 2),
            _Pattern("text", "в наявності", 2),
            _Pattern("text", "в наличии", 2),
        ),
    ),
    _SignalSpec(
        key="ecom_prices",
        category="ecommerce",
        homepage_observable=True,
        text_patterns=(
            _Pattern("text", "грн", 2),
            _Pattern("text", "uah", 2),
            _Pattern("text", "₴", 3),
            _Pattern("text", "ціна", 2),
            _Pattern("text", "цена", 2),
            _Pattern("text", "price", 2),
        ),
        min_score_detected=2,
    ),

    # Payments
    _SignalSpec(
        key="payments_online",
        category="payments",
        homepage_observable=False,
        text_patterns=(
            _Pattern("text", "оплата онлайн", 3),
            _Pattern("text", "онлайн оплата", 3),
            _Pattern("text", "online payment", 3),
            _Pattern("text", "оплатити онлайн", 3),
            _Pattern("text", "оплата карт", 2),
        ),
        url_patterns=(_Pattern("url", "/payment", 2), _Pattern("url", "/oplata", 2)),
    ),
    _SignalSpec(
        key="payments_processors",
        category="payments",
        homepage_observable=False,
        text_patterns=(
            _Pattern("text", "liqpay", 4),
            _Pattern("text", "monopay", 4),
            _Pattern("text", "wayforpay", 4),
            _Pattern("text", "fondy", 4),
            _Pattern("text", "portmone", 4),
            _Pattern("text", "apple pay", 3),
            _Pattern("text", "google pay", 3),
            _Pattern("text", "visa", 1),
            _Pattern("text", "mastercard", 1),
        ),
        min_score_detected=3,
    ),
    _SignalSpec(
        key="payments_cod",
        category="payments",
        homepage_observable=False,
        text_patterns=(
            _Pattern("text", "післяплата", 4),
            _Pattern("text", "наложенный платеж", 4),
            _Pattern("text", "накладений платіж", 4),
            _Pattern("text", "оплата при отриманні", 4),
            _Pattern("text", "оплата при получении", 4),
            _Pattern("text", "cash on delivery", 4),
        ),
    ),
    _SignalSpec(
        key="payments_bank_transfer",
        category="payments",
        homepage_observable=False,
        text_patterns=(
            _Pattern("text", "безготівков", 3),
            _Pattern("text", "безналич", 3),
            _Pattern("text", "реквізит", 2),
            _Pattern("text", "банківський переказ", 4),
            _Pattern("text", "банковский перевод", 4),
            _Pattern("text", "bank transfer", 4),
        ),
    ),

    # Delivery
    _SignalSpec(
        key="delivery_general",
        category="delivery",
        homepage_observable=True,
        url_patterns=(_Pattern("url", "/delivery", 3), _Pattern("url", "/dostavka", 3), _Pattern("url", "/shipping", 3)),
        text_patterns=(
            _Pattern("text", "доставка", 2),
            _Pattern("text", "shipping", 2),
            _Pattern("text", "доставимо", 2),
        ),
    ),
    _SignalSpec(
        key="delivery_carriers",
        category="delivery",
        homepage_observable=False,
        text_patterns=(
            _Pattern("text", "нова пошта", 4),
            _Pattern("text", "новая почта", 4),
            _Pattern("text", "укрпошта", 4),
            _Pattern("text", "укрпочта", 4),
            _Pattern("text", "meest", 3),
            _Pattern("text", "justin", 3),
        ),
    ),
    _SignalSpec(
        key="delivery_pickup",
        category="delivery",
        homepage_observable=False,
        text_patterns=(
            _Pattern("text", "самовивіз", 4),
            _Pattern("text", "самовывоз", 4),
            _Pattern("text", "pickup", 2),
            _Pattern("text", "забрати самостійно", 3),
        ),
    ),
    _SignalSpec(
        key="delivery_returns",
        category="delivery",
        homepage_observable=False,
        url_patterns=(_Pattern("url", "/return", 3), _Pattern("url", "/returns", 3), _Pattern("url", "/povernen", 3), _Pattern("url", "/vozvrat", 3)),
        text_patterns=(
            _Pattern("text", "повернення", 3),
            _Pattern("text", "возврат", 3),
            _Pattern("text", "обмін", 2),
            _Pattern("text", "обмен", 2),
            _Pattern("text", "return policy", 4),
        ),
    ),

    # Customer support
    _SignalSpec(
        key="support_phone",
        category="support",
        homepage_observable=True,
        text_patterns=(
            _Pattern("text", "+380", 4),
            _Pattern("text", "tel:", 3),
            _Pattern("text", "телефон", 2),
            _Pattern("text", "phone", 1),
        ),
        url_patterns=(_Pattern("url", "tel:", 4),),
    ),
    _SignalSpec(
        key="support_email",
        category="support",
        homepage_observable=True,
        text_patterns=(_Pattern("text", "@", 1), _Pattern("text", "email", 1)),
        url_patterns=(_Pattern("url", "mailto:", 4),),
        min_score_detected=3,
    ),
    _SignalSpec(
        key="support_contact_form",
        category="support",
        homepage_observable=True,
        url_patterns=(_Pattern("url", "/contact", 3), _Pattern("url", "/contacts", 3), _Pattern("url", "/kontakty", 3)),
        text_patterns=(
            _Pattern("text", "зв'язатися з нами", 3),
            _Pattern("text", "свяжитесь с нами", 3),
            _Pattern("text", "contact us", 3),
            _Pattern("text", "форма зворот", 3),
            _Pattern("text", "обратная связь", 3),
        ),
    ),
    _SignalSpec(
        key="support_faq",
        category="support",
        homepage_observable=False,
        url_patterns=(_Pattern("url", "/faq", 4), _Pattern("url", "/help", 2)),
        text_patterns=(
            _Pattern("text", "питання та відповіді", 4),
            _Pattern("text", "вопросы и ответы", 4),
            _Pattern("text", "faq", 3),
            _Pattern("text", "часті питання", 4),
        ),
    ),
    _SignalSpec(
        key="support_messenger_telegram",
        category="support",
        homepage_observable=True,
        url_patterns=(_Pattern("url", "t.me/", 4), _Pattern("url", "telegram.me/", 4)),
        text_patterns=(_Pattern("text", "telegram", 2),),
    ),
    _SignalSpec(
        key="support_messenger_viber",
        category="support",
        homepage_observable=True,
        url_patterns=(_Pattern("url", "viber://", 4), _Pattern("url", "viber.com", 4)),
        text_patterns=(_Pattern("text", "viber", 3),),
    ),
    _SignalSpec(
        key="support_live_chat",
        category="support",
        homepage_observable=False,
        text_patterns=(
            _Pattern("text", "онлайн чат", 3),
            _Pattern("text", "online chat", 3),
            _Pattern("text", "live chat", 3),
            _Pattern("text", "чат підтрим", 3),
            _Pattern("text", "чат поддержки", 3),
        ),
    ),

    # Business operations
    _SignalSpec(
        key="ops_account",
        category="operations",
        homepage_observable=True,
        url_patterns=(_Pattern("url", "/account", 3), _Pattern("url", "/profile", 2), _Pattern("url", "/cabinet", 3), _Pattern("url", "/my-account", 3)),
        text_patterns=(
            _Pattern("text", "особистий кабінет", 4),
            _Pattern("text", "личный кабинет", 4),
            _Pattern("text", "my account", 3),
            _Pattern("text", "вхід", 1),
        ),
        min_score_detected=3,
    ),
    _SignalSpec(
        key="ops_registration",
        category="operations",
        homepage_observable=False,
        url_patterns=(_Pattern("url", "/register", 3), _Pattern("url", "/signup", 3), _Pattern("url", "/registration", 3)),
        text_patterns=(
            _Pattern("text", "реєстрація", 3),
            _Pattern("text", "регистрация", 3),
            _Pattern("text", "sign up", 2),
            _Pattern("text", "create account", 3),
        ),
    ),
    _SignalSpec(
        key="ops_order_tracking",
        category="operations",
        homepage_observable=False,
        url_patterns=(_Pattern("url", "/track", 3), _Pattern("url", "/tracking", 3), _Pattern("url", "/order-status", 3)),
        text_patterns=(
            _Pattern("text", "відстежити замовлення", 4),
            _Pattern("text", "отследить заказ", 4),
            _Pattern("text", "статус замовлення", 3),
            _Pattern("text", "order tracking", 4),
        ),
    ),
    _SignalSpec(
        key="ops_loyalty_program",
        category="operations",
        homepage_observable=False,
        url_patterns=(_Pattern("url", "/loyalty", 3), _Pattern("url", "/bonus", 2)),
        text_patterns=(
            _Pattern("text", "програма лояльності", 4),
            _Pattern("text", "программа лояльности", 4),
            _Pattern("text", "бонусна програма", 4),
            _Pattern("text", "бонусная программа", 4),
            _Pattern("text", "loyalty program", 4),
        ),
    ),
    _SignalSpec(
        key="ops_b2b_wholesale",
        category="operations",
        homepage_observable=False,
        url_patterns=(_Pattern("url", "/wholesale", 4), _Pattern("url", "/b2b", 4), _Pattern("url", "/opt", 3)),
        text_patterns=(
            _Pattern("text", "опт", 2),
            _Pattern("text", "оптов", 2),
            _Pattern("text", "гурт", 2),
            _Pattern("text", "wholesale", 4),
            _Pattern("text", "b2b", 3),
            _Pattern("text", "для бізнесу", 2),
        ),
        min_score_detected=3,
    ),

    # Integrations / tech signals (usually unknown from homepage-only)
    _SignalSpec(
        key="integrations_crm",
        category="integrations",
        homepage_observable=False,
        text_patterns=(
            _Pattern("text", "bitrix24", 5),
            _Pattern("text", "бітрікс24", 5),
            _Pattern("text", "amoCRM", 5),
            _Pattern("text", "hubspot crm", 5),
            _Pattern("text", "salesforce", 5),
            _Pattern("text", "keycrm", 5),
        ),
    ),
    _SignalSpec(
        key="integrations_erp",
        category="integrations",
        homepage_observable=False,
        text_patterns=(
            _Pattern("text", "1c", 2),
            _Pattern("text", "1с", 2),
            _Pattern("text", "bas erp", 5),
            _Pattern("text", "sap", 3),
            _Pattern("text", "odoo", 4),
            _Pattern("text", "microsoft dynamics", 5),
        ),
        min_score_detected=4,
    ),
    _SignalSpec(
        key="integrations_marketing_analytics",
        category="integrations",
        homepage_observable=False,
        text_patterns=(
            _Pattern("text", "google analytics", 4),
            _Pattern("text", "gtm", 2),
            _Pattern("text", "google tag manager", 4),
            _Pattern("text", "facebook pixel", 4),
            _Pattern("text", "meta pixel", 4),
            _Pattern("text", "tiktok pixel", 4),
            _Pattern("text", "klaviyo", 4),
            _Pattern("text", "mailchimp", 4),
        ),
    ),
)


def extract_homepage_signals(page: ResearchPage, *, max_evidence_per_signal: int = 3) -> SignalsReport:
    """Extract deterministic business signals from an already-fetched homepage."""
    source_url = _safe_source_url(page)
    results: list[SignalResult] = []
    for spec in SIGNAL_SPECS:
        # Focused overrides for two e-commerce signals to reduce false negatives/positives.
        if spec.key == "ecom_category_links":
            results.append(_evaluate_category_links_signal(page, max_evidence=max_evidence_per_signal))
            continue
        if spec.key == "ecom_product_catalog":
            results.append(_evaluate_product_catalog_signal(page, max_evidence=max_evidence_per_signal))
            continue

        bounded = spec
        if spec.max_evidence != max_evidence_per_signal:
            bounded = _SignalSpec(
                key=spec.key,
                category=spec.category,
                text_patterns=spec.text_patterns,
                url_patterns=spec.url_patterns,
                homepage_observable=spec.homepage_observable,
                min_score_detected=spec.min_score_detected,
                max_evidence=max_evidence_per_signal,
            )
        results.append(_evaluate_spec(bounded, page))

    detected = sum(1 for s in results if s.status == SignalStatus.DETECTED)
    not_detected = sum(1 for s in results if s.status == SignalStatus.NOT_DETECTED)
    unknown = sum(1 for s in results if s.status == SignalStatus.UNKNOWN)
    return SignalsReport(
        source_url=source_url,
        signals=results,
        metadata={
            "total": len(results),
            "detected": detected,
            "not_detected": not_detected,
            "unknown": unknown,
        },
    )
