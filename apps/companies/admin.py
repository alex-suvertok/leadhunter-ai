"""Admin configuration for company models."""

from django.contrib import admin

from .models import Company, CompanyResearch, CompanySource, DiscoveryCategory


class CompanySourceInline(admin.TabularInline):
    model = CompanySource
    extra = 0
    fields = ("source_type", "source_url", "external_id", "automation_run", "discovered_at")
    readonly_fields = ("discovered_at",)
    show_change_link = True


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("name", "domain", "industry", "country", "created_at")
    list_filter = ("industry", "country", "created_at")
    search_fields = ("name", "domain", "website")
    ordering = ("-created_at",)
    readonly_fields = ("created_at", "updated_at")
    inlines = [CompanySourceInline]


@admin.register(CompanySource)
class CompanySourceAdmin(admin.ModelAdmin):
    list_display = ("company", "source_type", "external_id", "automation_run", "discovered_at")
    list_filter = ("source_type", "discovered_at")
    search_fields = ("company__name", "company__domain", "external_id", "source_url")
    ordering = ("-discovered_at",)
    readonly_fields = ("discovered_at",)
    list_select_related = ("company", "automation_run")


@admin.register(DiscoveryCategory)
class DiscoveryCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "slug", "is_active", "updated_at")
    list_filter = ("is_active", "updated_at")
    search_fields = ("name", "slug", "description")
    ordering = ("name",)
    readonly_fields = ("created_at", "updated_at")
    prepopulated_fields = {"slug": ("name",)}


@admin.register(CompanyResearch)
class CompanyResearchAdmin(admin.ModelAdmin):
    list_display = ("id", "company", "status", "requested_url", "final_url", "created_at", "duration_ms")
    list_filter = ("status", "created_at")
    search_fields = ("company__name", "company__domain", "requested_url", "final_url", "error_code", "error_message")
    ordering = ("-created_at",)
    readonly_fields = (
        "company",
        "status",
        "started_at",
        "completed_at",
        "duration_ms",
        "requested_url",
        "final_url",
        "page_data",
        "signals",
        "error_code",
        "error_message",
        "metadata",
        "created_at",
    )
    list_select_related = ("company",)

    def has_add_permission(self, request):  # noqa: ANN001, ANN201
        return False

    def has_change_permission(self, request, obj=None):  # noqa: ANN001, ANN201
        return False

    def has_delete_permission(self, request, obj=None):  # noqa: ANN001, ANN201
        return False
