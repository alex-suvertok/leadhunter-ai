"""Serializers for company API endpoints."""

from rest_framework import serializers

from .models import Company, CompanyResearch, normalize_domain


class CompanyListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Company
        fields = [
            "id",
            "name",
            "website",
            "domain",
            "industry",
            "country",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class CompanyDetailSerializer(serializers.ModelSerializer):
    lead_id = serializers.IntegerField(source="lead.id", read_only=True, allow_null=True)
    sources_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = Company
        fields = [
            "id",
            "name",
            "website",
            "domain",
            "industry",
            "country",
            "description",
            "employees_count",
            "lead_id",
            "sources_count",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class CompanyWriteSerializer(serializers.ModelSerializer):
    """Reusable write serializer for future ingestion endpoints/services."""

    class Meta:
        model = Company
        fields = [
            "name",
            "website",
            "domain",
            "industry",
            "country",
            "description",
            "employees_count",
        ]

    def validate_domain(self, value: str | None) -> str | None:
        # Keep serializer validation aligned with model/service normalization.
        if value is None:
            return value
        normalized = normalize_domain(value)
        return normalized

    def validate(self, attrs):
        attrs = super().validate(attrs)
        domain = attrs.get("domain")
        website = attrs.get("website")
        if not domain and website:
            attrs["domain"] = normalize_domain(website)
        return attrs


class CompanyResearchListSerializer(serializers.ModelSerializer):
    company_name = serializers.CharField(source="company.name", read_only=True)
    company_domain = serializers.CharField(source="company.domain", read_only=True)

    class Meta:
        model = CompanyResearch
        fields = [
            "id",
            "company",
            "company_name",
            "company_domain",
            "status",
            "started_at",
            "completed_at",
            "duration_ms",
            "requested_url",
            "final_url",
            "error_code",
            "created_at",
        ]
        read_only_fields = fields


class CompanyResearchDetailSerializer(serializers.ModelSerializer):
    company_name = serializers.CharField(source="company.name", read_only=True)
    company_domain = serializers.CharField(source="company.domain", read_only=True)

    class Meta:
        model = CompanyResearch
        fields = [
            "id",
            "company",
            "company_name",
            "company_domain",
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
        ]
        read_only_fields = fields
