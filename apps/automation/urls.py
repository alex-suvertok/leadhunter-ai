"""URL routes for the automation app."""

from rest_framework.routers import DefaultRouter

from .views import AutomationRunViewSet

router = DefaultRouter()
router.register(r"runs", AutomationRunViewSet, basename="automation-run")

urlpatterns = router.urls
