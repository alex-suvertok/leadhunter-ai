"""Research service for company homepage analysis."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from apps.companies.models import Company

from .client import (
    BlockedURLError,
    SafeHTTPClient,
    UnsupportedContentTypeError,
    WebsiteFetchError,
    validate_public_http_url,
)
from .parser import parse_homepage_html
from .schemas import ResearchError, ResearchPage, ResearchResult, ResearchStatus
from .signals import extract_homepage_signals


class WebsiteResearchService:
    """Fetch and parse a company's homepage into a normalized research result."""

    def __init__(
        self,
        *,
        client: SafeHTTPClient | None = None,
        max_text_chars: int = 10000,
        max_links: int = 100,
        max_headings: int = 20,
    ) -> None:
        self.client = client or SafeHTTPClient()
        self.max_text_chars = max_text_chars
        self.max_links = max_links
        self.max_headings = max_headings

    def research_company(self, company: Company) -> ResearchResult:
        """Research only the company homepage (no crawling)."""
        website_url = (company.website or "").strip() or None
        domain = (company.domain or "").strip() or None

        if not website_url:
            # Conservative fallback: if only domain is known, try https://domain.
            if domain:
                website_url = f"https://{domain}"
            else:
                return ResearchResult(
                    company_id=getattr(company, "id", None),
                    domain=domain,
                    website_url=None,
                    status=ResearchStatus.UNSUPPORTED,
                    error=ResearchError(code="missing_website", message="Company has no website URL."),
                )

        try:
            validate_public_http_url(website_url)
        except BlockedURLError as exc:
            return self._result(
                company=company,
                website_url=website_url,
                status=ResearchStatus.BLOCKED,
                code="blocked_url",
                message=str(exc),
            )
        except WebsiteFetchError as exc:
            return self._result(
                company=company,
                website_url=website_url,
                status=ResearchStatus.FAILED,
                code="invalid_url",
                message=str(exc),
            )

        try:
            response = self.client.fetch_html(website_url)
        except BlockedURLError as exc:
            return self._result(
                company=company,
                website_url=website_url,
                status=ResearchStatus.BLOCKED,
                code="blocked_url",
                message=str(exc),
            )
        except UnsupportedContentTypeError as exc:
            return self._result(
                company=company,
                website_url=website_url,
                status=ResearchStatus.UNSUPPORTED,
                code="unsupported_content_type",
                message=str(exc),
            )
        except WebsiteFetchError as exc:
            return self._result(
                company=company,
                website_url=website_url,
                status=ResearchStatus.FAILED,
                code="fetch_failed",
                message=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 - boundary for external/network parsing issues
            return self._result(
                company=company,
                website_url=website_url,
                status=ResearchStatus.FAILED,
                code="unexpected_error",
                message=f"Unexpected research error: {exc.__class__.__name__}",
            )

        try:
            parsed = parse_homepage_html(
                response.text,
                base_url=response.final_url,
                max_text_chars=self.max_text_chars,
                max_links=self.max_links,
                max_headings=self.max_headings,
            )
        except Exception as exc:  # noqa: BLE001
            return self._result(
                company=company,
                website_url=website_url,
                status=ResearchStatus.FAILED,
                code="parse_failed",
                message=f"Failed to parse HTML: {exc.__class__.__name__}",
            )

        page = ResearchPage(
            requested_url=response.requested_url,
            final_url=response.final_url,
            status_code=response.status_code,
            content_type=response.content_type,
            title=parsed.title,
            meta_description=parsed.meta_description,
            canonical_url=parsed.canonical_url,
            h1=parsed.h1,
            h2=parsed.h2,
            visible_text=parsed.visible_text,
            internal_links=parsed.internal_links,
            external_links=parsed.external_links,
        )

        signals_report = extract_homepage_signals(page)

        if self._is_empty_content(page):
            # Transport succeeded (200 HTML) but the document contains no usable
            # homepage content (e.g. a ~518-byte anti-bot/JS-challenge stub):
            # no visible text, title, headings, or links. Zero detected signals
            # alone does NOT trigger this — a contentful page stays success.
            return ResearchResult(
                company_id=getattr(company, "id", None),
                domain=domain,
                website_url=website_url,
                status=ResearchStatus.UNSUPPORTED,
                error=ResearchError(
                    code="empty_content",
                    message="Homepage returned no visible content (empty HTML stub).",
                ),
                page=page,
                signals=signals_report.to_dict(),
                metadata={
                    "encoding": response.encoding,
                    "bytes_downloaded": len(response.body),
                    "final_url": response.final_url,
                },
            )

        return ResearchResult(
            company_id=getattr(company, "id", None),
            domain=domain,
            website_url=website_url,
            status=ResearchStatus.SUCCESS,
            page=page,
            signals=signals_report.to_dict(),
            metadata={
                "encoding": response.encoding,
                "bytes_downloaded": len(response.body),
                "final_url": response.final_url,
            },
        )

    @staticmethod
    def _is_empty_content(page: ResearchPage) -> bool:
        """True only when ALL content signals are absent (stub-page guard)."""
        return (
            not (page.visible_text or "").strip()
            and not (page.title or "").strip()
            and not page.h1
            and not page.h2
            and not page.internal_links
            and not page.external_links
        )

    @staticmethod
    def _result(
        *,
        company: Company,
        website_url: str | None,
        status: ResearchStatus,
        code: str,
        message: str,
    ) -> ResearchResult:
        return ResearchResult(
            company_id=getattr(company, "id", None),
            domain=(company.domain or "").strip() or None,
            website_url=website_url,
            status=status,
            error=ResearchError(code=code, message=message),
        )


def research_result_to_dict(result: ResearchResult) -> dict[str, Any]:
    """Convenience serializer for JSON/logging/tests (no DB persistence)."""
    data = asdict(result)
    data["status"] = result.status.value
    return data
