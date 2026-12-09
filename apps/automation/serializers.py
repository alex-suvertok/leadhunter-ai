"""Serializers for automation API endpoints."""

from rest_framework import serializers

from .models import AutomationRun


class AutomationRunListSerializer(serializers.ModelSerializer):
    class Meta:
        model = AutomationRun
        fields = [
            "id",
            "external_execution_id",
            "status",
            "started_at",
            "finished_at",
            "discovered_count",
            "qualified_count",
            "created_at",
        ]
        read_only_fields = fields


class AutomationRunDetailSerializer(serializers.ModelSerializer):
    class Meta:
        model = AutomationRun
        fields = [
            "id",
            "external_execution_id",
            "status",
            "started_at",
            "finished_at",
            "discovered_count",
            "qualified_count",
            "error_message",
            "created_at",
        ]
        read_only_fields = fields
