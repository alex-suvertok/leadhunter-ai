"""Automation workflow models."""

from __future__ import annotations

from django.db import models
from django.db.models import Q


class AutomationRun(models.Model):
    """A single execution of a lead discovery/qualification workflow."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    external_execution_id = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        help_text="External workflow execution ID (e.g. n8n execution ID).",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    started_at = models.DateTimeField(blank=True, null=True)
    finished_at = models.DateTimeField(blank=True, null=True)
    discovered_count = models.PositiveIntegerField(default=0)
    qualified_count = models.PositiveIntegerField(default=0)
    error_message = models.TextField(blank=True, null=True)
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["external_execution_id"],
                condition=models.Q(external_execution_id__isnull=False),
                name="uniq_automation_run_external_execution_id",
            ),
            models.CheckConstraint(
                condition=Q(discovered_count__gte=0),
                name="automation_run_discovered_count_gte_0",
            ),
            models.CheckConstraint(
                condition=Q(qualified_count__gte=0),
                name="automation_run_qualified_count_gte_0",
            ),
        ]
        indexes = [
            models.Index(fields=["status"], name="automation_run_status_idx"),
            models.Index(fields=["created_at"], name="automation_run_created_idx"),
            models.Index(fields=["external_execution_id"], name="automation_run_ext_exec_idx"),
        ]

    def clean(self) -> None:
        super().clean()
        if isinstance(self.external_execution_id, str):
            self.external_execution_id = self.external_execution_id.strip() or None
        if isinstance(self.error_message, str):
            self.error_message = self.error_message.strip() or None

    def save(self, *args, **kwargs) -> None:
        if isinstance(self.external_execution_id, str):
            self.external_execution_id = self.external_execution_id.strip() or None
        if isinstance(self.error_message, str):
            self.error_message = self.error_message.strip() or None
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return f"AutomationRun({self.pk}, {self.status})"
