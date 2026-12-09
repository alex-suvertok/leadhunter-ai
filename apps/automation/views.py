"""API views for the automation app."""

from django.db.models import QuerySet
from rest_framework import mixins, viewsets
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import AutomationRun
from .serializers import AutomationRunDetailSerializer, AutomationRunListSerializer


class HealthCheckView(APIView):
    """Simple health endpoint used for readiness checks."""

    authentication_classes: list = []
    permission_classes: list = []

    def get(self, request: Request) -> Response:
        """Return service health status."""
        return Response({"status": "ok"})


class AutomationRunViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Read-only endpoints for automation runs."""

    queryset = AutomationRun.objects.all()

    def get_queryset(self) -> QuerySet[AutomationRun]:
        queryset = AutomationRun.objects.all().order_by("-created_at")
        status = self.request.query_params.get("status")
        if status:
            queryset = queryset.filter(status=status)
        return queryset

    def get_serializer_class(self):
        if self.action == "retrieve":
            return AutomationRunDetailSerializer
        return AutomationRunListSerializer
