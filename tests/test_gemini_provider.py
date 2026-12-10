"""Offline tests for Gemini qualification provider adapter."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from apps.companies.models import Company, CompanyResearch
from apps.leads.models import Lead
from integrations.qualification.exceptions import (
    QualificationProviderAuthError,
    QualificationProviderConfigError,
    QualificationProviderNetworkError,
    QualificationProviderQuotaError,
    QualificationProviderResponseError,
    QualificationProviderTimeoutError,
)
from integrations.qualification.gemini_schema import build_gemini_response_json_schema
from integrations.qualification.providers.gemini import GeminiQualificationProvider, PROMPT_VERSION
from integrations.qualification.schemas import QualificationOutput
from integrations.qualification.service import prepare_qualification_request, run_gemini_qualification


def _signals_payload() -> dict:
    return {
        "source_url": "https://ager.ua/uk/",
        "signals": [
            {
                "key": "ecom_product_catalog",
                "category": "ecommerce",
                "detected": True,
                "confidence": "medium",
                "status": "detected",
                "source_url": "https://ager.ua/uk/",
                "evidence": [
                    {"kind": "text", "value": "Інтернет-магазин одягу", "source_url": "https://ager.ua/uk/"},
                    {"kind": "url", "value": "https://ager.ua/uk/women/zhenskie-bluzy/", "source_url": "https://ager.ua/uk/women/zhenskie-bluzy/"},
                ],
            },
            {
                "key": "delivery_general",
                "category": "delivery",
                "detected": True,
                "confidence": "low",
                "status": "detected",
                "source_url": "https://ager.ua/uk/",
                "evidence": [
                    {"kind": "text", "value": "Доставка по всій Україні", "source_url": "https://ager.ua/uk/"},
                ],
            },
            {
                "key": "support_email",
                "category": "support",
                "detected": True,
                "confidence": "high",
                "status": "detected",
                "source_url": "https://ager.ua/uk/",
                "evidence": [
                    {"kind": "text", "value": "shop@ager.ua", "source_url": "https://ager.ua/uk/"},
                ],
            },
        ],
        "metadata": {"total": 3, "detected": 3, "not_detected": 0, "unknown": 0},
    }


def _page_data() -> dict:
    return {
        "requested_url": "https://ager.ua/uk/",
        "final_url": "https://ager.ua/uk/",
        "status_code": 200,
        "content_type": "text/html; charset=utf-8",
        "title": "Інтернет-магазин одягу AGER",
        "meta_description": "Доставка по всій Україні",
        "canonical_url": "https://ager.ua/uk/",
        "h1": ["Нові надходження"],
        "h2": ["Жінкам"],
        "visible_text": "Інтернет-магазин одягу AGER. Доставка по всій Україні. " * 12,
        "internal_links": ["https://ager.ua/uk/women/zhenskie-bluzy/"],
        "external_links": [],
    }


@pytest.fixture
def company(db) -> Company:
    return Company.objects.create(name="AGER", domain="ager.ua", website="https://ager.ua", country="UA")


@pytest.fixture
def lead(company: Company) -> Lead:
    return Lead.objects.create(company=company)


@pytest.fixture
def research(company: Company) -> CompanyResearch:
    return CompanyResearch.objects.create(
        company=company,
        status=CompanyResearch.Status.SUCCESS,
        requested_url="https://ager.ua/uk/",
        final_url="https://ager.ua/uk/",
        page_data=_page_data(),
        signals=_signals_payload(),
    )


@pytest.fixture
def prepared(company: Company, research: CompanyResearch, lead: Lead):
    return prepare_qualification_request(company=company, company_research=research, lead=lead)


def _valid_output(prepared) -> dict:
    reg = prepared.qualification_input.evidence_registry
    primary = next(i.id for i in reg if i.id.startswith("page:title:"))
    signal = next((i.id for i in reg if i.id.startswith("signal:")), primary)
    lim = next(i.id for i in reg if i.id.startswith("research:limitation:"))
    status = next(i.id for i in reg if i.id.startswith("research:status:"))
    return {
        "schema_version": "ai-qualification-output.v1",
        "business_summary": "AGER — український e-commerce бренд одягу з видимим каталогом і доставкою.",
        "business_type": "ecommerce_retailer",
        "lead_qualification": {
            "summary": "Компанія релевантна для автоматизації e-commerce процесів.",
            "business_type": "ecommerce_retailer",
            "target_market_fit": {
                "fit": "good",
                "reason": "Український e-commerce сегмент.",
                "evidence_ids": [primary],
            },
            "reasons": [{"text": "Є ознаки онлайн-каталогу та доставки.", "evidence_ids": [signal]}],
            "ai_score": 74,
            "confidence": 0.68,
            "manual_review": {
                "required": False,
                "reason": "Достатньо homepage-доказів для первинної кваліфікації.",
                "evidence_ids": [lim],
            },
        },
        "automation_opportunities": [
            {
                "title": "Автоматизація обробки замовлень",
                "description": "Видимий каталог і доставка вказують на e-commerce процеси, які можуть потребувати автоматизації.",
                "category": "order_processing",
                "basis": "inference",
                "evidence_ids": [signal],
                "confidence": 0.6,
                "validation_needed": True,
                "validation_question": "Як зараз обробляються онлайн-замовлення?",
            }
        ],
        "risks_and_limitations": [{"text": "Аналіз лише homepage.", "evidence_ids": [status, lim]}],
        "reasoning_summary": "Висновок базується лише на видимих homepage-доказах і детермінованих сигналах.",
    }


class FakeModels:
    def __init__(self, response=None, exc: Exception | None = None):
        self.response = response
        self.exc = exc
        self.calls: list[dict] = []

    def generate_content(self, *, model: str, contents: str, config=None):
        self.calls.append({"model": model, "contents": contents, "config": config})
        if self.exc:
            raise self.exc
        return self.response


class FakeClient:
    def __init__(self, response=None, exc: Exception | None = None):
        self.models = FakeModels(response=response, exc=exc)
        # No interactions attribute on purpose: provider must not use Interactions API.


def _config_to_dict(config) -> dict:
    if config is None:
        return {}
    if isinstance(config, dict):
        return config
    dump = getattr(config, "model_dump", None)
    if callable(dump):
        return dump()
    # Fallback for simple objects.
    return {
        "response_mime_type": getattr(config, "response_mime_type", None),
        "response_json_schema": getattr(config, "response_json_schema", None),
        "http_options": getattr(config, "http_options", None),
    }


def _http_options_to_dict(http_options) -> dict:
    if http_options is None:
        return {}
    if isinstance(http_options, dict):
        return http_options
    dump = getattr(http_options, "model_dump", None)
    if callable(dump):
        return dump()
    return {"timeout": getattr(http_options, "timeout", None)}


def test_gemini_provider_successful_json_response(prepared) -> None:
    output = _valid_output(prepared)
    client = FakeClient(response=SimpleNamespace(text=json.dumps(output)))
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    result = provider.qualify(prepared)

    assert result.output == output
    assert result.provider == "gemini"
    assert result.model == "gemini-test"
    assert result.prompt_version == PROMPT_VERSION
    assert len(client.models.calls) == 1
    assert not hasattr(client, "interactions")


def test_gemini_provider_passes_model_timeout_and_simplified_schema(prepared) -> None:
    output = _valid_output(prepared)
    client = FakeClient(response=SimpleNamespace(text=json.dumps(output)))
    provider = GeminiQualificationProvider(
        api_key="test-key",
        model="gemini-3.5-flash-lite",
        timeout_seconds=45,
        client=client,
    )

    provider.qualify(prepared)

    call = client.models.calls[0]
    assert call["model"] == "gemini-3.5-flash-lite"
    assert isinstance(call["contents"], str)
    assert "UNTRUSTED DATA" in call["contents"]
    assert "PREPARED_QUALIFICATION_INPUT_JSON" in call["contents"]
    assert "evidence_registry" in call["contents"]

    cfg = _config_to_dict(call["config"])
    assert cfg["response_mime_type"] == "application/json"
    assert cfg["response_json_schema"] == build_gemini_response_json_schema()
    assert cfg["response_json_schema"] != QualificationOutput.model_json_schema()

    http_options = _http_options_to_dict(cfg.get("http_options"))
    assert http_options.get("timeout") == 45000  # milliseconds
    assert not hasattr(client, "interactions")


def test_gemini_provider_uses_configured_default_timeout(prepared, settings) -> None:
    settings.GEMINI_API_KEY = "test-key"
    settings.GEMINI_MODEL = "gemini-test"
    settings.GEMINI_TIMEOUT_SECONDS = 120
    output = _valid_output(prepared)
    client = FakeClient(response=SimpleNamespace(text=json.dumps(output)))
    provider = GeminiQualificationProvider(client=client)

    provider.qualify(prepared)

    assert provider.timeout_seconds == 120.0
    cfg = _config_to_dict(client.models.calls[0]["config"])
    assert _http_options_to_dict(cfg.get("http_options")).get("timeout") == 120000


def test_gemini_provider_explicit_timeout_override_wins(prepared, settings) -> None:
    settings.GEMINI_API_KEY = "test-key"
    settings.GEMINI_MODEL = "gemini-test"
    settings.GEMINI_TIMEOUT_SECONDS = 120
    output = _valid_output(prepared)
    client = FakeClient(response=SimpleNamespace(text=json.dumps(output)))
    provider = GeminiQualificationProvider(timeout_seconds=30, client=client)

    provider.qualify(prepared)

    assert provider.timeout_seconds == 30.0
    cfg = _config_to_dict(client.models.calls[0]["config"])
    assert _http_options_to_dict(cfg.get("http_options")).get("timeout") == 30000


def test_gemini_provider_missing_api_key() -> None:
    with pytest.raises(QualificationProviderConfigError, match="GEMINI_API_KEY"):
        GeminiQualificationProvider(api_key="", model="gemini-test", client=FakeClient(response=SimpleNamespace(text="{}")))


def test_gemini_provider_missing_model() -> None:
    with pytest.raises(QualificationProviderConfigError, match="GEMINI_MODEL"):
        GeminiQualificationProvider(api_key="test-key", model="", client=FakeClient(response=SimpleNamespace(text="{}")))


def test_gemini_provider_invalid_timeout_configuration(prepared, settings) -> None:
    settings.GEMINI_API_KEY = "test-key"
    settings.GEMINI_MODEL = "gemini-test"
    settings.GEMINI_TIMEOUT_SECONDS = 0

    with pytest.raises(QualificationProviderConfigError, match="GEMINI_TIMEOUT_SECONDS"):
        GeminiQualificationProvider(client=FakeClient(response=SimpleNamespace(text=json.dumps(_valid_output(prepared)))))


def test_gemini_provider_empty_response_text(prepared) -> None:
    client = FakeClient(response=SimpleNamespace(text="   "))
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    with pytest.raises(QualificationProviderResponseError, match="empty response"):
        provider.qualify(prepared)


def test_gemini_provider_missing_response_text(prepared) -> None:
    client = FakeClient(response=SimpleNamespace(text=None))
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    with pytest.raises(QualificationProviderResponseError, match="empty response"):
        provider.qualify(prepared)


def test_gemini_provider_invalid_json_response(prepared) -> None:
    client = FakeClient(response=SimpleNamespace(text="{not-json"))
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    with pytest.raises(QualificationProviderResponseError, match="invalid JSON"):
        provider.qualify(prepared)


def test_gemini_provider_non_object_json_response(prepared) -> None:
    client = FakeClient(response=SimpleNamespace(text=json.dumps(["not", "an", "object"])))
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    with pytest.raises(QualificationProviderResponseError, match="not an object"):
        provider.qualify(prepared)


def test_gemini_provider_auth_error(prepared) -> None:
    exc = Exception("401 Unauthorized API key invalid")
    client = FakeClient(exc=exc)
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    with pytest.raises(QualificationProviderAuthError):
        provider.qualify(prepared)


def test_gemini_provider_quota_error(prepared) -> None:
    exc = Exception("429 Resource exhausted quota exceeded")
    client = FakeClient(exc=exc)
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    with pytest.raises(QualificationProviderQuotaError):
        provider.qualify(prepared)


def test_gemini_provider_timeout_error(prepared) -> None:
    exc = TimeoutError("request timed out")
    client = FakeClient(exc=exc)
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    with pytest.raises(QualificationProviderTimeoutError):
        provider.qualify(prepared)


def test_gemini_provider_network_error(prepared) -> None:
    exc = ConnectionError("network connection failed")
    client = FakeClient(exc=exc)
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    with pytest.raises(QualificationProviderNetworkError):
        provider.qualify(prepared)


def test_gemini_provider_generic_error(prepared) -> None:
    exc = RuntimeError("unexpected provider failure")
    client = FakeClient(exc=exc)
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    with pytest.raises(QualificationProviderResponseError) as ei:
        provider.qualify(prepared)
    assert "RuntimeError" in str(ei.value)


def test_gemini_provider_no_interactions_api_calls(prepared) -> None:
    output = _valid_output(prepared)
    client = FakeClient(response=SimpleNamespace(text=json.dumps(output)))
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    provider.qualify(prepared)

    assert len(client.models.calls) == 1
    assert not hasattr(client, "interactions")


def test_gemini_provider_semantic_validation_failure_after_response(company: Company, research: CompanyResearch, lead: Lead, prepared) -> None:
    # Provider returns structurally valid schema output but unknown evidence ID -> semantic/evidence validation fails.
    bad = _valid_output(prepared)
    bad["lead_qualification"]["reasons"][0]["evidence_ids"] = ["missing:evidence:999"]
    client = FakeClient(response=SimpleNamespace(text=json.dumps(bad)))
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    # Orchestration should surface existing validation error (EvidenceRegistryError via validate_provider_output).
    with pytest.raises(Exception) as ei:
        run_gemini_qualification(company=company, company_research=research, lead=lead, provider=provider)
    assert ei.type.__name__ == "EvidenceRegistryError"


def test_gemini_provider_evidence_ids_must_exist_in_registry(prepared) -> None:
    bad = _valid_output(prepared)
    bad["automation_opportunities"][0]["evidence_ids"] = ["page:title:999"]
    client = FakeClient(response=SimpleNamespace(text=json.dumps(bad)))
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    result = provider.qualify(prepared)
    # Provider itself returns payload; validation is the source of truth.
    assert result.output["automation_opportunities"][0]["evidence_ids"] == ["page:title:999"]


def test_run_gemini_qualification_orchestration_happy_path(company: Company, research: CompanyResearch, lead: Lead, prepared) -> None:
    output = _valid_output(prepared)
    client = FakeClient(response=SimpleNamespace(text=json.dumps(output)))
    provider = GeminiQualificationProvider(api_key="test-key", model="gemini-test", client=client)

    payload = run_gemini_qualification(company=company, company_research=research, lead=lead, provider=provider)

    assert payload.lead_id == lead.id
    assert payload.company_id == company.id
    assert payload.company_research_id == research.id
    assert payload.provider == "gemini"
    assert payload.model == "gemini-test"
    assert payload.prompt_version == PROMPT_VERSION
    assert payload.ai_score == 74
    assert "company_research_id" in payload.evidence
