"""Admin configuration for lead models."""

from django.contrib import admin

from .models import Lead, LeadAnalysis, LeadQualificationExecution


class LeadAnalysisInline(admin.TabularInline):
    model = LeadAnalysis
    extra = 0
    fields = ("final_score", "ai_score", "deterministic_score", "company_research", "confidence", "created_at")
    readonly_fields = ("created_at",)
    show_change_link = True
    ordering = ("-created_at",)


@admin.register(Lead)
class LeadAdmin(admin.ModelAdmin):
    list_display = ("company_name", "status", "score", "qualified_at", "updated_at")
    list_filter = ("status", "qualified_at", "created_at")
    search_fields = ("company__name", "company__domain")
    ordering = ("-updated_at",)
    readonly_fields = ("created_at", "updated_at")
    list_select_related = ("company",)
    inlines = [LeadAnalysisInline]

    @admin.display(description="Company", ordering="company__name")
    def company_name(self, obj: Lead) -> str:
        return obj.company.name


@admin.register(LeadAnalysis)
class LeadAnalysisAdmin(admin.ModelAdmin):
    list_display = ("lead", "company_research", "final_score", "ai_score", "deterministic_score", "confidence", "created_at")
    list_filter = ("ai_provider", "ai_model", "created_at")
    search_fields = ("lead__company__name", "lead__company__domain", "reason")
    ordering = ("-created_at",)
    readonly_fields = ("created_at",)
    list_select_related = ("lead", "lead__company", "company_research")


@admin.register(LeadQualificationExecution)
class LeadQualificationExecutionAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "lead",
        "company_research",
        "masked_idempotency_key",
        "status",
        "analysis",
        "http_status",
        "created_at",
        "updated_at",
    )
    list_filter = ("status", "created_at")
    search_fields = ("lead__company__name", "lead__company__domain", "idempotency_key", "error_code")
    ordering = ("-created_at",)
    list_select_related = ("lead", "lead__company", "company_research", "analysis")
    readonly_fields = (
        "lead",
        "company_research",
        "idempotency_key",
        "request_fingerprint",
        "status",
        "analysis",
        "response_payload",
        "http_status",
        "error_code",
        "error_message",
        "created_at",
        "updated_at",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.display(description="Idempotency key")
    def masked_idempotency_key(self, obj: LeadQualificationExecution) -> str:
        key = obj.idempotency_key or ""
        if len(key) <= 8:
            return "*" * len(key)
        return f"{key[:4]}...{key[-4:]}"
