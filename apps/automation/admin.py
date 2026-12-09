"""Admin configuration for automation models."""

from django.contrib import admin

from .models import AutomationRun


@admin.register(AutomationRun)
class AutomationRunAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "status",
        "external_execution_id",
        "started_at",
        "finished_at",
        "discovered_count",
        "qualified_count",
        "created_at",
    )
    list_filter = ("status", "started_at", "finished_at", "created_at")
    search_fields = ("external_execution_id", "error_message")
    ordering = ("-created_at",)
    readonly_fields = ("created_at",)
    list_select_related = ()
