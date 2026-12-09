"""URL configuration for LeadHunter AI."""

from django.contrib import admin
from django.urls import include, path

from rest_framework.routers import DefaultRouter

from apps.automation.views import HealthCheckView
from apps.companies.views import CompanyResearchViewSet

router = DefaultRouter()
router.register(r"api/v1/research", CompanyResearchViewSet, basename="company-research")

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/health/", HealthCheckView.as_view(), name="health-check"),
    path("api/v1/companies/", include("apps.companies.urls")),
    path("api/v1/leads/", include("apps.leads.urls")),
    path("api/v1/automation/", include("apps.automation.urls")),
    *router.urls,
]
