"""URL routes for the companies app."""

from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import CompanyResearchHistoryViewSet, CompanyViewSet

router = DefaultRouter()
router.register(r"", CompanyViewSet, basename="company")

urlpatterns = [
    path(
        "<int:company_id>/research/",
        CompanyResearchHistoryViewSet.as_view({"get": "list"}),
        name="company-research-history",
    ),
    *router.urls,
]
