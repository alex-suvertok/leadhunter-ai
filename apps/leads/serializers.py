"""Serializers for lead API endpoints."""

from rest_framework import serializers

from apps.companies.serializers import CompanyListSerializer

from .models import Lead, LeadAnalysis


class LeadAnalysisSerializer(serializers.ModelSerializer):
    class Meta:
        model = LeadAnalysis
        fields = [
            "id",
            "company_research",
            "ai_score",
            "deterministic_score",
            "final_score",
            "opportunities",
            "evidence",
            "reason",
            "confidence",
            "ai_provider",
            "ai_model",
            "prompt_version",
            "created_at",
        ]
        read_only_fields = fields


class LeadListSerializer(serializers.ModelSerializer):
    company_name = serializers.CharField(source="company.name", read_only=True)
    company_domain = serializers.CharField(source="company.domain", read_only=True, allow_null=True)

    class Meta:
        model = Lead
        fields = [
            "id",
            "company",
            "company_name",
            "company_domain",
            "status",
            "score",
            "qualified_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class LeadDetailSerializer(serializers.ModelSerializer):
    company = CompanyListSerializer(read_only=True)
    analyses = LeadAnalysisSerializer(many=True, read_only=True)
    latest_analysis = serializers.SerializerMethodField()

    class Meta:
        model = Lead
        fields = [
            "id",
            "company",
            "status",
            "score",
            "qualification_reason",
            "qualified_at",
            "created_at",
            "updated_at",
            "latest_analysis",
            "analyses",
        ]
        read_only_fields = fields

    def get_latest_analysis(self, obj: Lead) -> dict | None:
        # Uses prefetched analyses when available to avoid extra queries.
        analyses = list(obj.analyses.all())
        if not analyses:
            return None
        latest = max(analyses, key=lambda item: item.created_at)
        return LeadAnalysisSerializer(latest).data


class LeadQualificationRequestSerializer(serializers.Serializer):
    """Strict request body for POST /api/v1/leads/{id}/qualify/."""

    company_research_id = serializers.IntegerField(min_value=1, required=True)

    def validate(self, attrs):
        unknown = set(self.initial_data.keys()) - set(self.fields.keys())
        if unknown:
            raise serializers.ValidationError(
                {field: ["Unexpected field."] for field in sorted(unknown)}
            )
        return attrs
