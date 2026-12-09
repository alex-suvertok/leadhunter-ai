"""URL routes for the leads app."""

from rest_framework.routers import DefaultRouter

from .views import LeadViewSet

router = DefaultRouter()
router.register(r"", LeadViewSet, basename="lead")

urlpatterns = router.urls
