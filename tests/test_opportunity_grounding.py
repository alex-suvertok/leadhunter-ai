"""Tests for automation-opportunity grounding rules (Phase 7.4). Mocked, no external calls."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from apps.companies.models import Company, CompanyResearch
from apps.leads.models import Lead
from integrations.qualification.exceptions import EvidenceRegistryError
from integrations.qualification.providers.gemini import GeminiQualificationProvider
from integrations.qualification.schemas import AutomationOpportunity
from integrations.qualification.service import (
    build_analysis_payload,
    prepare_qualification_request,
    run_gemini_qualification,
    validate_provider_output,
)
from integrations.qualification.validators import validate_opportunity_semantics


def _signals() -> dict:
    specs = [("ecom_product_catalog", "ecommerce"), ("delivery_general", "delivery"), ("support_phone", "support")]
    items = [
        {"key": k, "category": c, "detected": True, "confidence": "medium", "status": "detected",
         "source_url": "https://shop.example.ua/",
         "evidence": [{"kind": "text", "value": f"ev-{k}", "source_url": "https://shop.example.ua/"}]}
        for k, c in specs
    ]
    return {"source_url": "https://shop.example.ua/", "signals": items,
            "metadata": {"total": 3, "detected": 3, "not_detected": 0, "unknown": 0}}


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(name="Shop", domain="shop.example.ua", website="https://shop.example.ua", country="UA")


@pytest.fixture
def lead(company: Company) -> Lead:
    return Lead.objects.create(company=company)


@pytest.fixture
def research(company: Company) -> CompanyResearch:
    return CompanyResearch.objects.create(
        company=company, status=CompanyResearch.Status.SUCCESS,
        requested_url="https://shop.example.ua/", final_url="https://shop.example.ua/",
        page_data={"title": "Shop", "visible_text": "x" * 600, "h1": ["H"], "internal_links": ["https://shop.example.ua/c"]},
        signals=_signals(),
    )


def _opportunity(**overrides) -> AutomationOpportunity:
    base = {
        "title": "Assess automation",
        "description": "Assess automation of Telegram/Viber customer inquiries.",
        "category": "customer_support",
        "basis": "hypothesis",
        "evidence_ids": ["signal:ecom_product_catalog:0"],
        "confidence": 0.6,
        "validation_needed": True,
        "validation_question": "How are inquiries currently handled?",
    }
    base.update(overrides)
    return AutomationOpportunity.model_validate(base)


def _valid_output(prepared, opportunity: dict) -> dict:
    reg = prepared.qualification_input.evidence_registry
    primary = next(i.id for i in reg if i.id.startswith("signal:"))
    research_lim = next(i.id for i in reg if i.id.startswith("research:limitation:"))
    opp = dict(opportunity)
    opp.setdefault("evidence_ids", [primary])
    return {
        "schema_version": "ai-qualification-output.v1",
        "business_summary": "Shop is an online retailer.",
        "business_type": "ecommerce_retailer",
        "lead_qualification": {
            "summary": "Relevant ecommerce lead.",
            "business_type": "ecommerce_retailer",
            "target_market_fit": {"fit": "good", "reason": "Visible signals.", "evidence_ids": [primary]},
            "reasons": [{"text": "Visible catalog evidence.", "evidence_ids": [primary]}],
            "ai_score": 72, "confidence": 0.8,
            "manual_review": {"required": False, "reason": "ok", "evidence_ids": [research_lim]},
        },
        "automation_opportunities": [opp],
        "risks_and_limitations": [{"text": "Homepage-only evidence.", "evidence_ids": [research_lim]}],
        "reasoning_summary": "Based on homepage evidence only.",
    }


# --- Prompt grounding rules ---

def test_prompt_contains_grounding_rules(company, research, lead):
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    provider = object.__new__(GeminiQualificationProvider)
    prompt = provider.build_prompt(prepared)
    assert "does NOT prove an existing bot" in prompt
    assert "Assess automation of Telegram/Viber customer inquiries" in prompt
    assert "partner cabinet" in prompt
    assert "published returns policy alone does not prove" in prompt
    assert "single or indirect evidence" in prompt


# --- Semantic warnings: presupposed systems ---

@pytest.mark.parametrize("description", [
    "Expand the existing Telegram bot features for order status.",
    "Розширення функцій Telegram-бота для статусів замовлень.",
    "Create a partner cabinet and commission management for dropshippers.",
])
def test_presupposed_existing_system_warns(description):
    opp = _opportunity(description=description)
    warnings = validate_opportunity_semantics(opp, index=0)
    assert "opportunity[0]:presupposed_existing_system" in warnings


def test_grounded_phrasing_no_presupposition_warning():
    opp = _opportunity(description="Assess automation of Telegram/Viber customer inquiries.")
    warnings = validate_opportunity_semantics(opp, index=0)
    assert "opportunity[0]:presupposed_existing_system" not in warnings


def test_single_evidence_observed_warns():
    opp = _opportunity(basis="observed", validation_needed=False, validation_question=None)
    warnings = validate_opportunity_semantics(opp, index=0)
    assert "opportunity[0]:single_evidence_observed" in warnings


# --- Payload-level behavior ---

def test_single_evidence_observed_forces_manual_review(company, research, lead):
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    out = _valid_output(prepared, {
        "title": "Returns automation", "description": "Structured returns intake.",
        "category": "order_processing", "basis": "observed", "confidence": 0.7,
        "validation_needed": False, "validation_question": None,
    })
    validated = validate_provider_output(out, prepared)
    payload = build_analysis_payload(validated, prepared, provider="gemini", model="m", prompt_version="v")
    assert payload.manual_review_required is True
    assert "opportunity[0]:single_evidence_observed" in payload.manual_review_reasons


def test_grounded_hypothesis_remains_valid_without_forced_review(company, research, lead):
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    out = _valid_output(prepared, {
        "title": "Assess dropshipping workflow automation",
        "description": "Investigate automation opportunities in the dropshipping workflow.",
        "category": "order_processing", "basis": "hypothesis", "confidence": 0.55,
        "validation_needed": True,
        "validation_question": "How are dropshipper orders and stock currently handled?",
    })
    validated = validate_provider_output(out, prepared)
    payload = build_analysis_payload(validated, prepared, provider="gemini", model="m", prompt_version="v")
    assert payload.manual_review_required is False
    assert payload.opportunities[0]["basis"] == "hypothesis"


def test_invalid_evidence_id_still_rejected(company, research, lead):
    prepared = prepare_qualification_request(company=company, company_research=research, lead=lead)
    out = _valid_output(prepared, {
        "title": "X", "description": "Y.", "category": "other", "basis": "hypothesis",
        "evidence_ids": ["signal:does_not_exist:0"], "confidence": 0.5,
        "validation_needed": True, "validation_question": "Q?",
    })
    with pytest.raises(EvidenceRegistryError):
        validate_provider_output(out, prepared)
