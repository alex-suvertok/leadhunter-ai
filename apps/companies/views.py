"""API views for companies."""

from django.db.models import Count, QuerySet
from django.shortcuts import get_object_or_404
from rest_framework import mixins, viewsets

from .models import Company, CompanyResearch
from .serializers import (
    CompanyDetailSerializer,
    CompanyListSerializer,
    CompanyResearchDetailSerializer,
    CompanyResearchListSerializer,
)


class CompanyViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Read-only endpoints for discovered companies."""

    queryset = Company.objects.all()

    def get_queryset(self) -> QuerySet[Company]:
        queryset = Company.objects.annotate(sources_count=Count("sources")).order_by("-created_at")

        domain = self.request.query_params.get("domain")
        industry = self.request.query_params.get("industry")
        country = self.request.query_params.get("country")

        if domain:
            queryset = queryset.filter(domain__iexact=domain.strip().lower())
        if industry:
            queryset = queryset.filter(industry__iexact=industry.strip())
        if country:
            queryset = queryset.filter(country__iexact=country.strip())
        return queryset

    def get_serializer_class(self):
        if self.action == "retrieve":
            return CompanyDetailSerializer
        return CompanyListSerializer


class CompanyResearchViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Read-only endpoints for persisted company research history."""

    queryset = CompanyResearch.objects.select_related("company").all()

    def get_queryset(self) -> QuerySet[CompanyResearch]:
        queryset = CompanyResearch.objects.select_related("company").order_by("-created_at", "-id")
        status = self.request.query_params.get("status")
        company_id = self.request.query_params.get("company")
        if status:
            queryset = queryset.filter(status=status.strip().lower())
        if company_id:
            queryset = queryset.filter(company_id=company_id)
        return queryset

    def get_serializer_class(self):
        if self.action == "retrieve":
            return CompanyResearchDetailSerializer
        return CompanyResearchListSerializer


class CompanyResearchHistoryViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """Read-only research history nested under a company."""

    serializer_class = CompanyResearchListSerializer

    def get_queryset(self) -> QuerySet[CompanyResearch]:
        company = get_object_or_404(Company, pk=self.kwargs["company_id"])
        return (
            CompanyResearch.objects.filter(company=company)
            .select_related("company")
            .order_by("-created_at", "-id")
        )
