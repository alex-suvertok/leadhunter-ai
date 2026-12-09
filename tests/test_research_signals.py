"""Tests for deterministic homepage business-signal extraction."""

from __future__ import annotations

from integrations.research.schemas import ResearchPage
from integrations.research.signals import (
    SignalStatus,
    extract_homepage_signals,
)


def make_page(**kwargs) -> ResearchPage:
    defaults = dict(
        requested_url="https://shop.example.ua/",
        final_url="https://shop.example.ua/",
        status_code=200,
        content_type="text/html",
        title="Shop",
        meta_description="",
        canonical_url="https://shop.example.ua/",
        h1=[],
        h2=[],
        visible_text="",
        internal_links=[],
        external_links=[],
    )
    defaults.update(kwargs)
    return ResearchPage(**defaults)


def get_signal(report, key: str):
    for s in report.signals:
        if s.key == key:
            return s
    raise AssertionError(f"Signal not found: {key}")


def test_detects_ecommerce_signals_from_ua_content_and_urls():
    page = make_page(
        title="Інтернет-магазин одягу",
        meta_description="Купити одяг з доставкою по Україні",
        h1=["Каталог товарів"],
        visible_text="Ціна від 499 грн. Додати в кошик. Оформити замовлення.",
        internal_links=[
            "https://shop.example.ua/catalog",
            "https://shop.example.ua/category/dresses",
            "https://shop.example.ua/cart",
            "https://shop.example.ua/checkout",
            "https://shop.example.ua/product/123",
        ],
    )
    report = extract_homepage_signals(page)

    catalog = get_signal(report, "ecom_product_catalog")
    cart = get_signal(report, "ecom_cart")
    checkout = get_signal(report, "ecom_checkout")
    product_pages = get_signal(report, "ecom_product_pages")
    prices = get_signal(report, "ecom_prices")
    category_links = get_signal(report, "ecom_category_links")

    assert catalog.detected is True and catalog.status == SignalStatus.DETECTED
    assert cart.detected is True
    assert checkout.detected is True
    assert product_pages.detected is True
    assert prices.detected is True
    assert category_links.detected is True
    assert catalog.source_url == "https://shop.example.ua/"
    assert any(e.kind == "url" for e in cart.evidence)


def test_detects_russian_and_english_signals():
    page = make_page(
        title="Online store",
        visible_text="Доставка и возврат. Онлайн оплата. Cash on delivery. Contact us. Create account.",
        internal_links=[
            "https://shop.example.ua/dostavka",
            "https://shop.example.ua/returns",
            "https://shop.example.ua/payment",
            "https://shop.example.ua/contacts",
            "https://shop.example.ua/signup",
        ],
    )
    report = extract_homepage_signals(page)

    assert get_signal(report, "delivery_general").detected is True
    assert get_signal(report, "delivery_returns").detected is True
    assert get_signal(report, "payments_online").detected is True
    assert get_signal(report, "support_contact_form").detected is True
    assert get_signal(report, "ops_registration").detected is True


def test_support_payment_delivery_and_ops_signals():
    page = make_page(
        visible_text=(
            "Телефон +380441234567. Email: info@shop.example.ua. "
            "Нова пошта, самовивіз. Післяплата або оплата карткою через LiqPay. "
            "Особистий кабінет, відстежити замовлення, програма лояльності, оптовим покупцям B2B."
        ),
        internal_links=[
            "https://shop.example.ua/account",
            "https://shop.example.ua/track-order",
            "https://shop.example.ua/loyalty",
            "https://shop.example.ua/wholesale",
            "https://shop.example.ua/faq",
        ],
        external_links=[
            "https://t.me/shop_support",
            "viber://chat?number=%2B380441234567",
            "mailto:info@shop.example.ua",
            "tel:+380441234567",
        ],
    )
    report = extract_homepage_signals(page)

    assert get_signal(report, "support_phone").detected is True
    assert get_signal(report, "support_email").detected is True
    assert get_signal(report, "support_faq").detected is True
    assert get_signal(report, "support_messenger_telegram").detected is True
    assert get_signal(report, "support_messenger_viber").detected is True
    assert get_signal(report, "payments_cod").detected is True
    assert get_signal(report, "payments_processors").detected is True
    assert get_signal(report, "delivery_carriers").detected is True
    assert get_signal(report, "delivery_pickup").detected is True
    assert get_signal(report, "ops_account").detected is True
    assert get_signal(report, "ops_order_tracking").detected is True
    assert get_signal(report, "ops_loyalty_program").detected is True
    assert get_signal(report, "ops_b2b_wholesale").detected is True


def test_not_detected_vs_unknown_distinction():
    # Homepage clearly has e-commerce nav but no checkout evidence -> checkout should be unknown, not "detected".
    page = make_page(
        title="Каталог одягу",
        h1=["Каталог"],
        visible_text="Новинки. Ціна 500 грн. Кошик.",
        internal_links=["https://shop.example.ua/catalog", "https://shop.example.ua/cart"],
    )
    report = extract_homepage_signals(page)

    catalog = get_signal(report, "ecom_product_catalog")
    checkout = get_signal(report, "ecom_checkout")
    crm = get_signal(report, "integrations_crm")

    # Multiple independent e-commerce clues on homepage => detected.
    assert catalog.status == SignalStatus.DETECTED
    assert checkout.status == SignalStatus.UNKNOWN
    assert checkout.detected is False
    assert crm.status == SignalStatus.UNKNOWN


def test_false_positive_guard_for_bare_at_sign():
    page = make_page(
        visible_text="Follow us @shopname for updates. Prices from 100 грн.",
        internal_links=["https://shop.example.ua/catalog"],
    )
    report = extract_homepage_signals(page)
    email = get_signal(report, "support_email")
    assert email.detected is False
    # no strong mailto and no clear email evidence
    assert email.status in {SignalStatus.NOT_DETECTED, SignalStatus.UNKNOWN}


def test_false_positive_guard_for_generic_terms():
    page = make_page(
        title="Business consulting",
        visible_text="We help business grow with strategy and analytics consulting.",
        internal_links=["https://shop.example.ua/about", "https://shop.example.ua/services"],
    )
    report = extract_homepage_signals(page)

    assert get_signal(report, "ecom_cart").detected is False
    assert get_signal(report, "payments_online").detected is False
    assert get_signal(report, "ops_b2b_wholesale").detected is False


def test_evidence_limit_and_source_url_are_preserved():
    page = make_page(
        final_url="https://shop.example.ua/home",
        visible_text="Телефон +380441111111, +380442222222, +380443333333, +380444444444",
        internal_links=["tel:+380441111111", "tel:+380442222222", "tel:+380443333333", "tel:+380444444444"],
    )
    report = extract_homepage_signals(page, max_evidence_per_signal=2)
    phone = get_signal(report, "support_phone")

    assert phone.detected is True
    assert len(phone.evidence) <= 2
    assert phone.source_url == "https://shop.example.ua/home"
    assert all(e.source_url for e in phone.evidence)


def test_deterministic_same_input_same_output():
    page = make_page(
        title="Магазин косметики",
        visible_text="Каталог. Ціна 250 грн. Доставка по Україні. Нова пошта.",
        internal_links=["https://shop.example.ua/catalog", "https://shop.example.ua/delivery"],
    )
    r1 = extract_homepage_signals(page)
    r2 = extract_homepage_signals(page)
    assert r1.to_dict() == r2.to_dict()


def test_no_evidence_when_not_detected():
    page = make_page(visible_text="Просто інформаційна сторінка про бренд.")
    report = extract_homepage_signals(page)
    checkout = get_signal(report, "ecom_checkout")
    assert checkout.detected is False
    assert checkout.evidence == []


def test_ager_like_homepage_regression_detects_catalog_and_category_links():
    """Offline regression based on persisted AGER CompanyResearch(pk=1) homepage snapshot."""
    page = make_page(
        requested_url="https://ager.ua/uk/?srsltid=AY6E960uWeqKt7A4e9I2rZs13TkRnRA4N_--YnzbqiEE0qBcxMbUHrkm",
        final_url="https://ager.ua/uk/?srsltid=AY6E960uWeqKt7A4e9I2rZs13TkRnRA4N_--YnzbqiEE0qBcxMbUHrkm",
        title="Інтернет - магазин одягу від 59 грн ᐅ Жіночий та чоловічий одяг в AGER.ua",
        meta_description="ᐅ AGER — інтернет-магазин модного, недорогого одягу для чоловіків та жінок. Доставка по всій Україні. ⭐ 100% Якість від виробника.",
        h1=["Нові надходження"],
        h2=["Жінкам", "Чоловікам", "Новини"],
        visible_text=(
            "Інтернет - магазин одягу від 59 грн ᐅ Жіночий та чоловічий одяг в AGER.ua "
            "По промокоду nolimits знижка -10%. Жінкам Блузки Джинси Домашній одяг Костюми Сукні ..."
        ),
        internal_links=[
            "https://ager.ua/uk/",
            "https://ager.ua/uk/women/",
            "https://ager.ua/uk/women/zhenskie-bluzy/",
            "https://ager.ua/uk/women/zhenskie-dzhinsy/",
            "https://ager.ua/uk/women/domashnyaya-odezhda-dlya-zhenshin/",
            "https://ager.ua/uk/women/zhenskie-kostyumy/",
            "https://ager.ua/uk/women/zhenskie-platya/",
            "https://ager.ua/uk/men/",
            "https://ager.ua/uk/men/muzhskie-dzhinsy/",
        ],
        external_links=[],
    )

    report = extract_homepage_signals(page)
    catalog = get_signal(report, "ecom_product_catalog")
    categories = get_signal(report, "ecom_category_links")
    delivery = get_signal(report, "delivery_general")

    assert catalog.status == SignalStatus.DETECTED
    assert catalog.detected is True
    assert any("інтернет-магазин" in e.value.lower() or "грн" in e.value.lower() or e.kind == "url" for e in catalog.evidence)
    assert catalog.source_url == page.final_url

    assert categories.status == SignalStatus.DETECTED
    assert categories.detected is True
    assert len(categories.evidence) >= 2
    assert all(e.kind == "url" for e in categories.evidence)
    assert any("/women/" in e.value for e in categories.evidence)

    # Conservative delivery detection remains detected (low/medium acceptable based on evidence strength).
    assert delivery.status == SignalStatus.DETECTED
    assert delivery.confidence.value in {"low", "medium", "high"}


def test_generic_navigation_links_do_not_count_as_product_categories():
    page = make_page(
        title="Company site",
        visible_text="Ласкаво просимо на наш сайт. Читайте блог та контакти.",
        internal_links=[
            "https://example.com/about",
            "https://example.com/contacts",
            "https://example.com/delivery",
            "https://example.com/blog",
            "https://example.com/privacy-policy",
            "https://example.com/terms",
        ],
    )
    report = extract_homepage_signals(page)
    categories = get_signal(report, "ecom_category_links")
    catalog = get_signal(report, "ecom_product_catalog")

    assert categories.detected is False
    assert categories.status == SignalStatus.NOT_DETECTED
    assert categories.evidence == []
    assert catalog.detected is False


def test_single_category_like_link_is_not_enough_for_category_signal():
    page = make_page(
        visible_text="Welcome",
        internal_links=["https://example.com/category/shoes", "https://example.com/about"],
    )
    report = extract_homepage_signals(page)
    categories = get_signal(report, "ecom_category_links")
    assert categories.detected is False
    assert categories.status == SignalStatus.NOT_DETECTED
