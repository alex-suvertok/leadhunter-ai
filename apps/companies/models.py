"""Company discovery models."""

from __future__ import annotations

from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q


def normalize_domain(value: str | None) -> str | None:
    """Normalize a domain/URL-like value for deduplication.

    Normalization rules (intentionally conservative):
    - trim whitespace and lowercase
    - accept either a bare domain or a URL (with/without scheme)
    - strip scheme, path, query, fragment
    - strip leading "www."
    - strip a single port
    - strip trailing dots

    Returns ``None`` for empty/malformed values that do not look like a domain.
    """
    if value is None:
        return None

    raw = value.strip().lower()
    if not raw:
        return None

    # urlsplit needs a scheme to reliably parse netloc for URL-like inputs.
    candidate = raw if "://" in raw else f"//{raw}"
    parsed = urlsplit(candidate)
    host = (parsed.hostname or "").strip().strip(".")

    # Fallback for bare values urlsplit couldn't parse as hostname.
    if not host:
        host = raw.split("/")[0].split("?")[0].split("#")[0].strip().strip(".")

    if host.startswith("www."):
        host = host[4:]

    # Remove any accidental port remnants (hostname normally excludes it).
    if ":" in host:
        host = host.split(":", 1)[0]

    host = host.strip().strip(".")

    # Basic sanity check: require a dot or localhost; reject spaces/obvious junk.
    if not host or " " in host or "/" in host:
        return None
    if host != "localhost" and "." not in host:
        return None
    if any(ch in host for ch in "@\\"):
        # Userinfo or path separators should not survive into a normalized domain.
        return None

    return host


def normalize_company_domain(company: "Company") -> None:
    """Normalize company.domain in-place (used by save, serializers, bulk flows)."""
    normalized = normalize_domain(company.domain)
    if not normalized and company.website:
        normalized = normalize_domain(company.website)
    company.domain = normalized


class Company(models.Model):
    """A real-world business discovered by the system."""

    name = models.CharField(max_length=255)
    website = models.URLField(max_length=500, blank=True, null=True)
    domain = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="Normalized domain used for deduplication when available.",
    )
    industry = models.CharField(max_length=255, blank=True, null=True)
    country = models.CharField(max_length=100, blank=True, null=True)
    description = models.TextField(blank=True, null=True)
    employees_count = models.PositiveIntegerField(
        blank=True,
        null=True,
        validators=[MinValueValidator(0)],
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "companies"
        constraints = [
            models.UniqueConstraint(
                fields=["domain"],
                condition=Q(domain__isnull=False),
                name="uniq_company_domain_when_present",
            ),
            models.CheckConstraint(
                condition=Q(employees_count__isnull=True) | Q(employees_count__gte=0),
                name="company_employees_count_gte_0",
            ),
        ]
        indexes = [
            models.Index(fields=["domain"], name="companies_domain_idx"),
            models.Index(fields=["name"], name="companies_name_idx"),
            models.Index(fields=["created_at"], name="companies_created_at_idx"),
        ]

    def clean(self) -> None:
        """Model-level validation/normalization hook."""
        super().clean()
        normalize_company_domain(self)
        # Normalize website whitespace to None for consistency.
        if isinstance(self.website, str):
            website = self.website.strip()
            self.website = website or None
        if isinstance(self.name, str):
            self.name = self.name.strip()

    def save(self, *args, **kwargs) -> None:
        """Validate and persist company with normalized domain.

        ``full_clean()`` ensures model validators run for regular ORM saves.
        Bulk operations bypass ``save()`` and must normalize/validate explicitly.
        """
        # Normalize before full_clean so validators/constraints see canonical values.
        normalize_company_domain(self)
        if isinstance(self.website, str):
            website = self.website.strip()
            self.website = website or None
        if isinstance(self.name, str):
            self.name = self.name.strip()
        self.full_clean()
        super().save(*args, **kwargs)

    @classmethod
    def prepare_for_bulk_create(cls, companies: list["Company"]) -> list["Company"]:
        """Normalize and validate Company instances before ``bulk_create()``.

        Bulk operations bypass ``save()``, so callers must use this helper (or
        equivalent explicit normalization) before persisting.
        """
        for company in companies:
            normalize_company_domain(company)
            if isinstance(company.website, str):
                company.website = company.website.strip() or None
            if isinstance(company.name, str):
                company.name = company.name.strip()
            company.full_clean()
        return companies

    def __str__(self) -> str:
        return self.name


class CompanySource(models.Model):
    """A source record describing where a company was discovered."""

    class SourceType(models.TextChoices):
        MANUAL = "manual", "Manual"
        WEBSITE = "website", "Website"
        DIRECTORY = "directory", "Directory"
        IMPORT = "import", "Import"
        API = "api", "API"
        SERPAPI = "serpapi", "SerpApi"
        OTHER = "other", "Other"

    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="sources",
    )
    source_type = models.CharField(max_length=50, choices=SourceType.choices)
    source_url = models.URLField(max_length=1000, blank=True, null=True)
    external_id = models.CharField(max_length=255, blank=True, null=True)
    raw_data = models.JSONField(default=dict, blank=True)
    discovered_at = models.DateTimeField(auto_now_add=True)
    automation_run = models.ForeignKey(
        "automation.AutomationRun",
        on_delete=models.SET_NULL,
        related_name="company_sources",
        blank=True,
        null=True,
    )

    class Meta:
        ordering = ["-discovered_at"]
        constraints = [
            # Same external identifier from the same source type should not be duplicated.
            models.UniqueConstraint(
                fields=["source_type", "external_id"],
                condition=Q(external_id__isnull=False),
                name="uniq_company_source_type_external_id",
            ),
            # When no external id exists, prevent obvious duplicate URL-based source rows.
            models.UniqueConstraint(
                fields=["company", "source_type", "source_url"],
                condition=Q(external_id__isnull=True) & Q(source_url__isnull=False),
                name="uniq_company_source_company_type_url_no_ext",
            ),
        ]
        indexes = [
            models.Index(fields=["source_type", "external_id"], name="company_source_type_ext_idx"),
            models.Index(fields=["discovered_at"], name="company_source_discovered_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        if isinstance(self.external_id, str):
            self.external_id = self.external_id.strip() or None
        if isinstance(self.source_url, str):
            self.source_url = self.source_url.strip() or None

    def save(self, *args, **kwargs) -> None:
        if isinstance(self.external_id, str):
            self.external_id = self.external_id.strip() or None
        if isinstance(self.source_url, str):
            self.source_url = self.source_url.strip() or None
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"{self.company.name} ({self.source_type})"


class CompanyResearch(models.Model):
    """One persisted website research execution for a company (history preserved)."""

    class Status(models.TextChoices):
        SUCCESS = "success", "Success"
        FAILED = "failed", "Failed"
        BLOCKED = "blocked", "Blocked"
        UNSUPPORTED = "unsupported", "Unsupported"

    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        related_name="research_runs",
    )
    status = models.CharField(max_length=20, choices=Status.choices)
    started_at = models.DateTimeField(blank=True, null=True)
    completed_at = models.DateTimeField(blank=True, null=True)
    duration_ms = models.PositiveIntegerField(blank=True, null=True)
    requested_url = models.URLField(max_length=1000, blank=True, null=True)
    final_url = models.URLField(max_length=1000, blank=True, null=True)
    page_data = models.JSONField(default=dict, blank=True)
    signals = models.JSONField(default=dict, blank=True)
    error_code = models.CharField(max_length=100, blank=True, null=True)
    error_message = models.TextField(blank=True, null=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=["success", "failed", "blocked", "unsupported"]),
                name="company_research_status_valid",
            ),
        ]
        indexes = [
            models.Index(fields=["company", "created_at"], name="company_research_company_idx"),
            models.Index(fields=["status", "created_at"], name="company_research_status_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        if isinstance(self.requested_url, str):
            self.requested_url = self.requested_url.strip() or None
        if isinstance(self.final_url, str):
            self.final_url = self.final_url.strip() or None
        if isinstance(self.error_code, str):
            self.error_code = self.error_code.strip() or None
        if isinstance(self.error_message, str):
            self.error_message = self.error_message.strip() or None
        if self.page_data is None:
            self.page_data = {}
        if self.signals is None:
            self.signals = {}
        if self.metadata is None:
            self.metadata = {}

    def save(self, *args, **kwargs) -> None:
        if isinstance(self.requested_url, str):
            self.requested_url = self.requested_url.strip() or None
        if isinstance(self.final_url, str):
            self.final_url = self.final_url.strip() or None
        if isinstance(self.error_code, str):
            self.error_code = self.error_code.strip() or None
        if isinstance(self.error_message, str):
            self.error_message = self.error_message.strip() or None
        if self.page_data is None:
            self.page_data = {}
        if self.signals is None:
            self.signals = {}
        if self.metadata is None:
            self.metadata = {}
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"CompanyResearch(company_id={self.company_id}, status={self.status})"

class DiscoveryCategory(models.Model):
    """A configurable discovery category/search query definition."""

    name = models.CharField(max_length=120, unique=True)
    slug = models.SlugField(max_length=140, unique=True)
    description = models.TextField(blank=True, default="")
    search_queries = models.JSONField(default=list, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "discovery categories"
        indexes = [
            models.Index(fields=["is_active"], name="discovery_cat_active_idx"),
            models.Index(fields=["slug"], name="discovery_cat_slug_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        if isinstance(self.name, str):
            self.name = self.name.strip()
        if isinstance(self.slug, str):
            self.slug = self.slug.strip().lower()
        if isinstance(self.description, str):
            self.description = self.description.strip()

        queries = self.search_queries
        if not isinstance(queries, list):
            raise ValidationError({"search_queries": "Search queries must be a list of strings."})

        normalized: list[str] = []
        for item in queries:
            if not isinstance(item, str):
                raise ValidationError({"search_queries": "Each search query must be a string."})
            value = item.strip()
            if not value:
                raise ValidationError({"search_queries": "Search queries cannot be empty."})
            normalized.append(value)
        # Keep normalized values to avoid accidental whitespace duplicates.
        self.search_queries = normalized

    def save(self, *args, **kwargs) -> None:
        if isinstance(self.name, str):
            self.name = self.name.strip()
        if isinstance(self.slug, str):
            self.slug = self.slug.strip().lower()
        if isinstance(self.description, str):
            self.description = self.description.strip()
        if isinstance(self.search_queries, list):
            self.search_queries = [q.strip() for q in self.search_queries if isinstance(q, str)]
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.name
