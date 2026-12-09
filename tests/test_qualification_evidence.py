"""Tests for deterministic evidence registry builder/resolver (Phase 5.1.4)."""

from __future__ import annotations

import copy

import pytest

from integrations.qualification.evidence import (
    build_evidence_registry,
    build_resolved_evidence_map,
    resolve_evidence_ids,
    validate_evidence_registry,
)
from integrations.qualification.exceptions import EvidenceRegistryError
from integrations.qualification.schemas import EvidenceOrigin, EvidenceType, QualificationInput


def _minimal_input() -> dict:
    return {
        "schema_version": "ai-qualification-input.v1",
        "analysis_type": "lead_qualification_v1",
        "company_context": {"name": "AGER"},
        "research_context": {"research_status": "success", "limitations": ["homepage_only"]},
    }


def _full_input() -> dict:
    return {
        "schema_version": "ai-qualification-input.v1",
        "analysis_type": "lead_qualification_v1",
        "company_context": {
            "company_id": 1,
            "lead_id": 2,
            "name": "AGER",
            "domain": "ager.ua",
            "website": "https://ager.ua",
            "country": "UA",
            "industry": "Apparel / E-commerce",
            "discovery": {"category": "ecommerce_ua", "query": "odyag", "source_types": ["serpapi"]},
        },
        "website_research": {
            "title": "Інтернет-магазин одягу AGER",
            "meta_description": "Доставка по всій Україні",
            "headings": {"h1": ["Нові надходження"], "h2": ["Жінкам", "Чоловікам"]},
            "visible_text_excerpt": "Інтернет-магазин ... Доставка по всій Україні ... Ціна від 499 грн",
            "relevant_internal_links": [
                {"url": "https://ager.ua/uk/women/zhenskie-bluzy/", "label_hint": "category"},
                {"url": "https://ager.ua/uk/contacts/", "label_hint": "contacts"},
            ],
        },
        "deterministic_signals": [
            {
                "signal_key": "ecom_product_catalog",
                "category": "ecommerce",
                "status": "detected",
                "confidence": "medium",
                "evidence_ids": [],
            },
            {
                "signal_key": "delivery_general",
                "category": "delivery",
                "status": "detected",
                "confidence": "low",
                "evidence_ids": [],
            },
        ],
        "research_context": {
            "company_research_id": 1,
            "research_status": "success",
            "inspected_url": "https://ager.ua/uk/",
            "final_url": "https://ager.ua/uk/?srsltid=abc",
            "researched_at": "2026-12-08T20:40:00Z",
            "limitations": ["homepage_only", "not_detected_does_not_mean_absent_sitewide"],
        },
    }


def _signal_evidence_payload() -> dict:
    return {
        "ecom_product_catalog": [
            {"kind": "text", "value": "Інтернет-магазин одягу", "source_url": "https://ager.ua/uk/"},
            {"kind": "url", "value": "https://ager.ua/uk/women/zhenskie-bluzy/", "source_url": "https://ager.ua/uk/women/zhenskie-bluzy/"},
        ],
        "delivery_general": [
            {"kind": "text", "value": "Доставка по всій Україні", "source_url": "https://ager.ua/uk/"},
        ],
    }


def test_build_registry_minimal_input() -> None:
    registry = build_evidence_registry(_minimal_input())
    assert [item.id for item in registry] == ["research:status:0", "research:limitation:0"]
    assert registry[0].origin == EvidenceOrigin.RESEARCH_CONTEXT
    assert registry[0].type == EvidenceType.RESEARCH_STATUS
    assert registry[0].content == "success"


def test_build_registry_full_input_with_page_signal_and_research_evidence() -> None:
    registry = build_evidence_registry(_full_input(), signal_evidence=_signal_evidence_payload())
    ids = [item.id for item in registry]
    assert ids[:4] == ["page:title:0", "page:meta_description:0", "page:h1:0", "page:h2:0"]
    assert "page:visible_text:0" in ids
    assert "page:internal_link:0" in ids
    assert "signal:ecom_product_catalog:0" in ids
    assert "signal:delivery_general:0" in ids
    assert ids[-2:] == ["research:status:0", "research:limitation:0"] or "research:limitation:1" in ids

    by_id = {i.id: i for i in registry}
    assert by_id["signal:ecom_product_catalog:0"].signal_key == "ecom_product_catalog"
    assert by_id["signal:ecom_product_catalog:0"].origin == EvidenceOrigin.DETERMINISTIC_SIGNAL
    assert by_id["research:limitation:1"].type == EvidenceType.RESEARCH_LIMITATION


def test_build_registry_handles_empty_signals_and_missing_optional_sections() -> None:
    payload = _minimal_input()
    payload["website_research"] = None
    payload["deterministic_signals"] = []
    registry = build_evidence_registry(payload, signal_evidence={})
    assert [i.id for i in registry] == ["research:status:0", "research:limitation:0"]


def test_failed_blocked_unsupported_research_status_is_preserved() -> None:
    for status in ["failed", "blocked", "unsupported"]:
        payload = _minimal_input()
        payload["research_context"] = {"research_status": status, "limitations": ["homepage_only"]}
        registry = build_evidence_registry(payload)
        assert registry[0].id == "research:status:0"
        assert registry[0].content == status
        assert registry[0].type == EvidenceType.RESEARCH_STATUS


def test_determinism_same_input_same_registry_and_ids() -> None:
    payload = _full_input()
    evidence = _signal_evidence_payload()
    r1 = build_evidence_registry(copy.deepcopy(payload), signal_evidence=copy.deepcopy(evidence))
    r2 = build_evidence_registry(copy.deepcopy(payload), signal_evidence=copy.deepcopy(evidence))
    assert [i.model_dump() for i in r1] == [i.model_dump() for i in r2]
    assert [i.id for i in r1] == [i.id for i in r2]


def test_dedup_preserves_source_url_provenance() -> None:
    payload = _full_input()
    payload["website_research"]["relevant_internal_links"] = [
        {"url": "https://ager.ua/uk/women/", "label_hint": "category"},
        {"url": "https://ager.ua/uk/women/", "label_hint": "category"},  # duplicate same source+content
        {"url": "https://ager.ua/uk/men/", "label_hint": "category"},
    ]
    # same content as first link but different source URL should NOT be merged
    payload["deterministic_signals"].append(
        {"signal_key": "ecom_category_links", "category": "ecommerce", "status": "detected", "confidence": "medium", "evidence_ids": []}
    )
    evidence = _signal_evidence_payload()
    evidence["ecom_category_links"] = [
        {"kind": "url", "value": "https://ager.ua/uk/women/", "source_url": "https://ager.ua/uk/other-source/"}
    ]
    registry = build_evidence_registry(payload, signal_evidence=evidence)
    internal_links = [i for i in registry if i.id.startswith("page:internal_link:")]
    # duplicate (same type/source_url/content) removed; remaining IDs are sequential after dedup
    assert [i.id for i in internal_links] == ["page:internal_link:0", "page:internal_link:1"]
    assert [i.content for i in internal_links] == [
        "https://ager.ua/uk/women/",
        "https://ager.ua/uk/men/",
    ]
    # different source URL keeps a separate signal evidence item
    assert "signal:ecom_category_links:0" in [i.id for i in registry]


def test_no_evidence_fabricated_for_missing_fields() -> None:
    payload = _minimal_input()
    payload["research_context"] = {"research_status": "failed", "limitations": []}
    registry = build_evidence_registry(payload)
    assert [i.id for i in registry] == ["research:status:0"]
    assert all(not i.id.startswith("page:") for i in registry)
    assert all(not i.id.startswith("signal:") for i in registry)


def test_visible_text_short_produces_one_item() -> None:
    payload = _minimal_input()
    payload["website_research"] = {
        "title": None, "meta_description": None, "headings": {"h1": [], "h2": []},
        "visible_text_excerpt": "Короткий опис магазину одягу.", "relevant_internal_links": [],
    }
    registry = build_evidence_registry(payload)
    items = [i for i in registry if i.id.startswith("page:visible_text:")]
    assert [i.id for i in items] == ["page:visible_text:0"]
    assert items[0].content == "Короткий опис магазину одягу."


def test_visible_text_exactly_200_chars_produces_one_item() -> None:
    text = ("word " * 40)  # 200 chars including trailing space
    assert len(text) == 200
    payload = _minimal_input()
    payload["website_research"] = {
        "title": None, "meta_description": None, "headings": {"h1": [], "h2": []},
        "visible_text_excerpt": text, "relevant_internal_links": [],
    }
    registry = build_evidence_registry(payload)
    items = [i for i in registry if i.id.startswith("page:visible_text:")]
    assert len(items) == 1
    assert items[0].content == " ".join(text.split())


def test_visible_text_chunking_is_deterministic_and_preserves_content() -> None:
    text = ("Інтернет-магазин одягу AGER. Доставка по Україні. Оплата при отриманні. ") * 6
    normalized = " ".join(text.split())
    payload = _minimal_input()
    payload["website_research"] = {
        "title": None, "meta_description": None, "headings": {"h1": [], "h2": []},
        "visible_text_excerpt": text, "relevant_internal_links": [],
    }
    r1 = build_evidence_registry(payload)
    r2 = build_evidence_registry(copy.deepcopy(payload))
    i1 = [i for i in r1 if i.id.startswith("page:visible_text:")]
    i2 = [i for i in r2 if i.id.startswith("page:visible_text:")]
    assert [i.model_dump() for i in i1] == [i.model_dump() for i in i2]
    assert [i.id for i in i1] == [f"page:visible_text:{n}" for n in range(len(i1))]
    assert all(len(i.content) <= 200 for i in i1)
    assert len(i1) > 1
    # sequential non-overlapping chunks preserve all normalized non-whitespace content
    assert "".join(i.content.replace(" ", "") for i in i1) == normalized.replace(" ", "")


def test_visible_text_prefers_whitespace_boundary() -> None:
    # Force boundary near end: 190 'a' chars + space + 20 'b' chars + space + rest
    text = ("a" * 190) + " " + ("b" * 30) + " " + ("c" * 30)
    payload = _minimal_input()
    payload["website_research"] = {
        "title": None, "meta_description": None, "headings": {"h1": [], "h2": []},
        "visible_text_excerpt": text, "relevant_internal_links": [],
    }
    items = [i for i in build_evidence_registry(payload) if i.id.startswith("page:visible_text:")]
    assert len(items) >= 2
    assert all(len(i.content) <= 200 for i in items)
    # first chunk should end at whitespace boundary (not cut mid-token)
    assert items[0].content == ("a" * 190)


def test_visible_text_long_unbroken_text_falls_back_to_exact_200_split() -> None:
    # Use non-repeating content so chunks are not deduped by contract (type,url,content).
    text = "".join(chr(ord('a') + (i % 26)) for i in range(450))
    assert len(text) == 450
    payload = _minimal_input()
    payload["website_research"] = {
        "title": None, "meta_description": None, "headings": {"h1": [], "h2": []},
        "visible_text_excerpt": text, "relevant_internal_links": [],
    }
    items = [i for i in build_evidence_registry(payload) if i.id.startswith("page:visible_text:")]
    assert [len(i.content) for i in items] == [200, 200, 50]
    assert "".join(i.content for i in items) == text


def test_visible_text_4000_char_input_produces_no_more_than_25_chunks() -> None:
    # Worst-case for whitespace preference: words that force split near 160-char boundary.
    # Use repeated "word " (5 chars) to create frequent whitespace boundaries.
    # Make content unique per chunk to avoid contract dedup collapsing identical tuples.
    words = [f"w{i:04d} " for i in range(900)]
    text = ("".join(words))[:4000]
    assert len(text) == 4000
    payload = _minimal_input()
    payload["website_research"] = {
        "title": None, "meta_description": None, "headings": {"h1": [], "h2": []},
        "visible_text_excerpt": text, "relevant_internal_links": [],
    }
    items = [i for i in build_evidence_registry(payload) if i.id.startswith("page:visible_text:")]
    assert 1 < len(items) <= 25
    assert all(len(i.content) <= 200 for i in items)
    assert [i.id for i in items] == [f"page:visible_text:{n}" for n in range(len(items))]
    assert all(i.type == EvidenceType.VISIBLE_TEXT and i.origin == EvidenceOrigin.PAGE_FIELD for i in items)


def test_visible_text_empty_produces_no_evidence() -> None:
    payload = _minimal_input()
    payload["website_research"] = {
        "title": None, "meta_description": None, "headings": {"h1": [], "h2": []},
        "visible_text_excerpt": "   \n\t  ", "relevant_internal_links": [],
    }
    registry = build_evidence_registry(payload)
    assert not any(i.id.startswith("page:visible_text:") for i in registry)


def test_visible_text_chunks_preserve_source_url() -> None:
    text = ("Доставка по Україні. Оплата карткою. ") * 20
    payload = _minimal_input()
    payload["research_context"] = {"research_status": "success", "limitations": [], "final_url": "https://ager.ua/uk/"}
    payload["website_research"] = {
        "title": None, "meta_description": None, "headings": {"h1": [], "h2": []},
        "visible_text_excerpt": text, "relevant_internal_links": [],
    }
    items = [i for i in build_evidence_registry(payload) if i.id.startswith("page:visible_text:")]
    assert len(items) > 1
    assert all(i.source_url == "https://ager.ua/uk/" for i in items)


def test_visible_text_duplicate_chunks_same_tuple_collapse_to_one() -> None:
    # Two identical normalized chunks with same type/source_url/content must collapse.
    repeated_chunk = ("word " * 40).strip()  # 199 chars
    payload = _minimal_input()
    payload["research_context"] = {"research_status": "success", "limitations": [], "final_url": "https://ager.ua/uk/"}
    payload["website_research"] = {
        "title": None, "meta_description": None, "headings": {"h1": [], "h2": []},
        "visible_text_excerpt": repeated_chunk + " " + repeated_chunk,
        "relevant_internal_links": [],
    }
    registry = build_evidence_registry(payload)
    items = [i for i in registry if i.id.startswith("page:visible_text:")]
    assert len(items) == 1
    assert items[0].id == "page:visible_text:0"
    assert items[0].content == repeated_chunk
    assert items[0].source_url == "https://ager.ua/uk/"



def test_not_detected_and_unknown_signals_do_not_create_positive_signal_evidence_when_no_payload() -> None:
    payload = _minimal_input()
    payload["deterministic_signals"] = [
        {"signal_key": "ecom_cart", "category": "ecommerce", "status": "not_detected", "confidence": "none", "evidence_ids": []},
        {"signal_key": "payments_online", "category": "payments", "status": "unknown", "confidence": "none", "evidence_ids": []},
    ]
    registry = build_evidence_registry(payload, signal_evidence={})
    assert not any(i.id.startswith("signal:") for i in registry)


def test_unknown_signal_evidence_keys_are_rejected_as_untrusted() -> None:
    payload = _minimal_input()
    payload["deterministic_signals"] = [
        {"signal_key": "ecom_cart", "category": "ecommerce", "status": "detected", "confidence": "high", "evidence_ids": []},
    ]
    with pytest.raises(EvidenceRegistryError, match="unknown/untrusted signal keys"):
        build_evidence_registry(
            payload,
            signal_evidence={"evil_signal": [{"kind": "text", "value": "fake", "source_url": "https://evil.example"}]},
        )


def test_signal_evidence_malformed_payload_rejected() -> None:
    payload = _minimal_input()
    payload["deterministic_signals"] = [
        {"signal_key": "ecom_cart", "category": "ecommerce", "status": "detected", "confidence": "high", "evidence_ids": []},
    ]
    with pytest.raises(EvidenceRegistryError, match="must be a list"):
        build_evidence_registry(payload, signal_evidence={"ecom_cart": {"kind": "text", "value": "x"}})
    with pytest.raises(EvidenceRegistryError, match="must be a mapping"):
        build_evidence_registry(payload, signal_evidence={"ecom_cart": ["bad"]})


def test_signal_evidence_empty_value_does_not_create_item() -> None:
    payload = _minimal_input()
    payload["deterministic_signals"] = [
        {"signal_key": "ecom_cart", "category": "ecommerce", "status": "detected", "confidence": "high", "evidence_ids": []},
    ]
    registry = build_evidence_registry(payload, signal_evidence={"ecom_cart": [{"kind": "text", "value": "   ", "source_url": "https://ager.ua/"}]})
    assert not any(i.id.startswith("signal:") for i in registry)


def test_builder_is_pure_no_db_or_network(monkeypatch) -> None:
    # Guard against accidental DB/network usage.
    import socket

    def _blocked(*args, **kwargs):
        raise AssertionError("network access is not allowed in evidence builder tests")

    monkeypatch.setattr(socket, "socket", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)

    registry = build_evidence_registry(_full_input(), signal_evidence=_signal_evidence_payload())
    assert registry


def test_signal_ids_are_sequential_after_dedup_within_signal_key() -> None:
    payload = _minimal_input()
    payload["deterministic_signals"] = [
        {"signal_key": "ecom_cart", "category": "ecommerce", "status": "detected", "confidence": "high", "evidence_ids": []},
        {"signal_key": "delivery_general", "category": "delivery", "status": "detected", "confidence": "low", "evidence_ids": []},
    ]
    signal_evidence = {
        "ecom_cart": [
            {"kind": "text", "value": "Кошик", "source_url": "https://ager.ua/cart/"},
            {"kind": "text", "value": "Кошик", "source_url": "https://ager.ua/cart/"},  # duplicate tuple
            {"kind": "text", "value": "Оформити замовлення", "source_url": "https://ager.ua/cart/"},
        ],
        "delivery_general": [
            {"kind": "text", "value": "Доставка", "source_url": "https://ager.ua/"},
        ],
    }
    registry = build_evidence_registry(payload, signal_evidence=signal_evidence)
    cart = [i for i in registry if i.id.startswith("signal:ecom_cart:")]
    delivery = [i for i in registry if i.id.startswith("signal:delivery_general:")]
    assert [i.id for i in cart] == ["signal:ecom_cart:0", "signal:ecom_cart:1"]
    assert [i.content for i in cart] == ["Кошик", "Оформити замовлення"]
    assert [i.id for i in delivery] == ["signal:delivery_general:0"]


def test_research_limitation_ids_are_sequential_after_dedup() -> None:
    payload = _minimal_input()
    payload["research_context"] = {
        "research_status": "success",
        "limitations": ["homepage_only", "homepage_only", "no_js_rendering"],
        "final_url": "https://ager.ua/uk/",
    }
    registry = build_evidence_registry(payload)
    limitations = [i for i in registry if i.id.startswith("research:limitation:")]
    assert [i.id for i in limitations] == ["research:limitation:0", "research:limitation:1"]
    assert [i.content for i in limitations] == ["homepage_only", "no_js_rendering"]


def test_every_registry_id_is_resolvable() -> None:
    registry = build_evidence_registry(_full_input(), signal_evidence=_signal_evidence_payload())
    ids = [i.id for i in registry]
    resolved = resolve_evidence_ids(ids, registry)
    assert [i.id for i in resolved] == ids



def test_validate_registry_rejects_duplicate_ids_and_invalid_origin_type() -> None:
    item = {
        "id": "research:limitation:0",
        "source_url": "https://ager.ua/uk/",
        "type": "research_limitation",
        "content": "homepage_only",
        "origin": "research_context",
    }
    with pytest.raises(EvidenceRegistryError, match="Duplicate evidence registry ID"):
        validate_evidence_registry([item, copy.deepcopy(item)])

    bad = copy.deepcopy(item)
    bad["id"] = "page:title:0"
    bad["origin"] = "page_field"
    bad["type"] = "research_limitation"
    with pytest.raises(EvidenceRegistryError, match="invalid origin/type"):
        validate_evidence_registry([bad])


def test_validate_registry_rejects_empty_content() -> None:
    bad = {
        "id": "research:status:0",
        "source_url": None,
        "type": "research_status",
        "content": "   ",
        "origin": "research_context",
    }
    with pytest.raises(EvidenceRegistryError):
        validate_evidence_registry([bad])


def test_registry_overflow_raises_instead_of_silent_truncation() -> None:
    payload = _full_input()
    # Keep schema-valid input but create a registry larger than 120.
    payload["website_research"]["relevant_internal_links"] = [
        {"url": f"https://ager.ua/uk/item/{i}/", "label_hint": "category"} for i in range(30)
    ]
    payload["research_context"]["limitations"] = [f"limitation_{i}" for i in range(20)]
    signal_evidence = {f"sig_{i}": [{"kind": "text", "value": f"evidence {i}", "source_url": "https://ager.ua/uk/"}] for i in range(90)}
    payload["deterministic_signals"] = [
        {"signal_key": f"sig_{i}", "category": "other", "status": "detected", "confidence": "low", "evidence_ids": []}
        for i in range(90)
    ]
    with pytest.raises(EvidenceRegistryError, match="exceeds max items"):
        build_evidence_registry(payload, signal_evidence=signal_evidence)

    # validator also rejects oversized registries
    too_many = [
        {
            "id": f"research:limitation:{i}",
            "source_url": None,
            "type": "research_limitation",
            "content": f"limitation_{i}",
            "origin": "research_context",
        }
        for i in range(121)
    ]
    with pytest.raises(EvidenceRegistryError, match="exceeds max items"):
        validate_evidence_registry(too_many)


def test_resolve_evidence_ids_returns_structured_items_and_preserves_order() -> None:
    registry = build_evidence_registry(_full_input(), signal_evidence=_signal_evidence_payload())
    ids = ["research:status:0", "page:title:0", "signal:delivery_general:0"]
    resolved = resolve_evidence_ids(ids, registry)
    assert [i.id for i in resolved] == ids
    assert resolved[1].type == EvidenceType.PAGE_TITLE


def test_resolve_unknown_id_raises() -> None:
    registry = build_evidence_registry(_minimal_input())
    with pytest.raises(EvidenceRegistryError, match="Unknown evidence ID"):
        resolve_evidence_ids(["research:limitation:999"], registry)


def test_resolve_duplicate_registry_ids_raises() -> None:
    registry = build_evidence_registry(_minimal_input())
    dup = [registry[0].model_dump(), registry[0].model_dump()]
    with pytest.raises(EvidenceRegistryError, match="Duplicate evidence registry ID"):
        resolve_evidence_ids(["research:status:0"], dup)


def test_resolve_duplicate_requested_ids_is_explicit_and_deterministic() -> None:
    registry = build_evidence_registry(_minimal_input())
    resolved = resolve_evidence_ids(["research:status:0", "research:status:0"], registry)
    assert [i.id for i in resolved] == ["research:status:0", "research:status:0"]
    resolved_map = build_resolved_evidence_map(["research:status:0", "research:status:0"], registry)
    assert list(resolved_map.keys()) == ["research:status:0"]


def test_research_limitations_distinguishable_from_status() -> None:
    registry = build_evidence_registry(_minimal_input())
    by_type = [(i.type, i.id) for i in registry]
    assert (EvidenceType.RESEARCH_STATUS, "research:status:0") in by_type
    assert (EvidenceType.RESEARCH_LIMITATION, "research:limitation:0") in by_type
