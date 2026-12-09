"""Lead and lead analysis models."""

from __future__ import annotations

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


class Lead(models.Model):
    """A company tracked as a potential customer."""

    class Status(models.TextChoices):
        NEW = "new", "New"
        QUALIFIED = "qualified", "Qualified"
        REJECTED = "rejected", "Rejected"
        ARCHIVED = "archived", "Archived"

    company = models.OneToOneField(
        "companies.Company",
        on_delete=models.CASCADE,
        related_name="lead",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.NEW,
    )
    score = models.PositiveSmallIntegerField(
        blank=True,
        null=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
        help_text="Current lead score (0-100).",
    )
    qualification_reason = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    qualified_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ["-updated_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(score__isnull=True) | (Q(score__gte=0) & Q(score__lte=100)),
                name="lead_score_between_0_100",
            ),
        ]
        indexes = [
            models.Index(fields=["status"], name="leads_status_idx"),
            models.Index(fields=["score"], name="leads_score_idx"),
            models.Index(fields=["created_at"], name="leads_created_at_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        if isinstance(self.qualification_reason, str):
            self.qualification_reason = self.qualification_reason.strip() or None

    def save(self, *args, **kwargs) -> None:
        if isinstance(self.qualification_reason, str):
            self.qualification_reason = self.qualification_reason.strip() or None
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"Lead({self.company.name}, {self.status})"


class LeadAnalysis(models.Model):
    """A single analysis result for a lead (history is preserved)."""

    lead = models.ForeignKey(
        Lead,
        on_delete=models.CASCADE,
        related_name="analyses",
    )
    company_research = models.ForeignKey(
        "companies.CompanyResearch",
        on_delete=models.PROTECT,
        related_name="lead_analyses",
        null=True,
        blank=True,
    )
    ai_score = models.PositiveSmallIntegerField(
        blank=True,
        null=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    deterministic_score = models.PositiveSmallIntegerField(
        blank=True,
        null=True,
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    final_score = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(100)],
    )
    opportunities = models.JSONField(default=list, blank=True)
    evidence = models.JSONField(default=dict, blank=True)
    reason = models.TextField()
    confidence = models.DecimalField(
        max_digits=4,
        decimal_places=3,
        blank=True,
        null=True,
        validators=[MinValueValidator(0), MaxValueValidator(1)],
        help_text="Model confidence from 0.000 to 1.000.",
    )
    ai_provider = models.CharField(max_length=100, blank=True, null=True)
    ai_model = models.CharField(max_length=100, blank=True, null=True)
    prompt_version = models.CharField(max_length=50, blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "lead analyses"
        constraints = [
            models.CheckConstraint(
                condition=Q(ai_score__isnull=True) | (Q(ai_score__gte=0) & Q(ai_score__lte=100)),
                name="lead_analysis_ai_score_0_100",
            ),
            models.CheckConstraint(
                condition=Q(deterministic_score__isnull=True)
                | (Q(deterministic_score__gte=0) & Q(deterministic_score__lte=100)),
                name="lead_analysis_det_score_0_100",
            ),
            models.CheckConstraint(
                condition=Q(final_score__gte=0) & Q(final_score__lte=100),
                name="lead_analysis_final_score_0_100",
            ),
            models.CheckConstraint(
                condition=Q(confidence__isnull=True) | (Q(confidence__gte=0) & Q(confidence__lte=1)),
                name="lead_analysis_confidence_0_1",
            ),
        ]
        indexes = [
            models.Index(fields=["created_at"], name="lead_analysis_created_idx"),
            models.Index(fields=["final_score"], name="lead_analysis_final_score_idx"),
            models.Index(fields=["company_research", "created_at"], name="lead_analysis_research_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        if isinstance(self.reason, str):
            self.reason = self.reason.strip()
        if isinstance(self.ai_provider, str):
            self.ai_provider = self.ai_provider.strip() or None
        if isinstance(self.ai_model, str):
            self.ai_model = self.ai_model.strip() or None
        if isinstance(self.prompt_version, str):
            self.prompt_version = self.prompt_version.strip() or None
        # Normalize float inputs (e.g. 0.82) to a Decimal with max 3 dp.
        if isinstance(self.confidence, float):
            from decimal import Decimal, ROUND_HALF_UP
            self.confidence = Decimal(str(self.confidence)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)

    def save(self, *args, **kwargs) -> None:
        if isinstance(self.reason, str):
            self.reason = self.reason.strip()
        if isinstance(self.ai_provider, str):
            self.ai_provider = self.ai_provider.strip() or None
        if isinstance(self.ai_model, str):
            self.ai_model = self.ai_model.strip() or None
        if isinstance(self.prompt_version, str):
            self.prompt_version = self.prompt_version.strip() or None
        if isinstance(self.confidence, float):
            from decimal import Decimal, ROUND_HALF_UP
            self.confidence = Decimal(str(self.confidence)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"LeadAnalysis(lead_id={self.lead_id}, score={self.final_score})"


class LeadQualificationExecution(models.Model):
    """Persisted idempotent execution claim/result for qualification API calls."""

    class Status(models.TextChoices):
        PROCESSING = "processing", "Processing"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    lead = models.ForeignKey(
        Lead,
        on_delete=models.CASCADE,
        related_name="qualification_executions",
    )
    company_research = models.ForeignKey(
        "companies.CompanyResearch",
        on_delete=models.PROTECT,
        related_name="qualification_executions",
    )
    idempotency_key = models.CharField(max_length=128)
    request_fingerprint = models.CharField(max_length=64)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PROCESSING)
    analysis = models.ForeignKey(
        LeadAnalysis,
        on_delete=models.SET_NULL,
        related_name="qualification_executions",
        null=True,
        blank=True,
    )
    response_payload = models.JSONField(default=dict, blank=True)
    http_status = models.PositiveSmallIntegerField(null=True, blank=True)
    error_code = models.CharField(max_length=100, blank=True, null=True)
    error_message = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["idempotency_key"],
                name="lead_qual_exec_idempotency_key_uniq",
            ),
            models.UniqueConstraint(
                fields=["lead", "company_research"],
                condition=Q(status="processing"),
                name="lead_qual_exec_one_processing_per_target",
            ),
        ]
        indexes = [
            models.Index(fields=["lead", "company_research", "created_at"], name="lead_qual_exec_target_idx"),
            models.Index(fields=["status", "created_at"], name="lead_qual_exec_status_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        if isinstance(self.idempotency_key, str):
            self.idempotency_key = self.idempotency_key.strip()
        if isinstance(self.request_fingerprint, str):
            self.request_fingerprint = self.request_fingerprint.strip()
        if isinstance(self.error_code, str):
            self.error_code = self.error_code.strip() or None
        if isinstance(self.error_message, str):
            self.error_message = self.error_message.strip() or None

    def save(self, *args, **kwargs) -> None:
        if isinstance(self.idempotency_key, str):
            self.idempotency_key = self.idempotency_key.strip()
        if isinstance(self.request_fingerprint, str):
            self.request_fingerprint = self.request_fingerprint.strip()
        if isinstance(self.error_code, str):
            self.error_code = self.error_code.strip() or None
        if isinstance(self.error_message, str):
            self.error_message = self.error_message.strip() or None
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return (
            f"LeadQualificationExecution(id={self.pk}, lead_id={self.lead_id}, "
            f"research_id={self.company_research_id}, status={self.status})"
        )
