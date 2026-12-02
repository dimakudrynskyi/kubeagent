from __future__ import annotations

from typing import Any

from django.db import transaction
from rest_framework import serializers, status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import SAFE_METHODS, BasePermission, IsAdminUser
from rest_framework.request import Request
from rest_framework.response import Response

from apps.configs.models import KINDS, ConfigVersion
from apps.configs.validation import ConfigInvalid, json_schema, validate_config

VALID_KINDS = {k for k, _ in KINDS}


class ReadAuthenticatedWriteStaff(BasePermission):
    """Any logged-in user (and service tokens) may read configs; only staff publish new versions."""

    def has_permission(self, request: Request, view: Any) -> bool:
        user = request.user
        if not (user and user.is_authenticated):
            return False
        return request.method in SAFE_METHODS or bool(user.is_staff)


class ConfigVersionSerializer(serializers.ModelSerializer):  # type: ignore[type-arg]
    created_by = serializers.StringRelatedField()  # type: ignore[var-annotated]

    class Meta:
        model = ConfigVersion
        fields = ["kind", "version", "data", "is_active", "comment", "created_at", "created_by"]


@api_view(["GET"])
def snapshot_view(request: Request) -> Response:
    return Response(ConfigVersion.snapshot())


@api_view(["GET", "POST"])
@permission_classes([ReadAuthenticatedWriteStaff])
def kind_view(request: Request, kind: str) -> Response:
    if kind not in VALID_KINDS:
        return Response({"detail": f"unknown kind {kind}"}, status=status.HTTP_404_NOT_FOUND)
    if request.method == "GET":
        versions = ConfigVersion.objects.filter(kind=kind)
        return Response(ConfigVersionSerializer(versions, many=True).data)
    body: Any = request.data
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict):
        return Response({"detail": "body must be {data: {...}, comment?: str}"}, status=400)
    try:
        data = validate_config(kind, data)
    except ConfigInvalid as exc:
        return Response({"detail": str(exc), "errors": exc.errors}, status=status.HTTP_400_BAD_REQUEST)
    created = ConfigVersion.publish(kind, data, comment=str(body.get("comment", "")), user=request.user)
    return Response(ConfigVersionSerializer(created).data, status=status.HTTP_201_CREATED)


@api_view(["GET"])
def schema_view(request: Request, kind: str) -> Response:
    """JSON Schema of a kind's data (pydantic), for the UI form; 404 for kinds without a model."""
    if kind not in VALID_KINDS:
        return Response({"detail": f"unknown kind {kind}"}, status=status.HTTP_404_NOT_FOUND)
    schema = json_schema(kind)
    if schema is None:
        return Response(
            {"detail": f"{kind} has no schema; any JSON object"}, status=status.HTTP_404_NOT_FOUND
        )
    return Response(schema)


@api_view(["POST"])
@permission_classes([IsAdminUser])
def activate_view(request: Request, kind: str, version: int) -> Response:
    """Make an earlier version active again; it is re-validated against the current models, so a
    version saved before a schema change cannot be activated into services that would reject it."""
    if kind not in VALID_KINDS:
        return Response({"detail": f"unknown kind {kind}"}, status=status.HTTP_404_NOT_FOUND)
    target = ConfigVersion.objects.filter(kind=kind, version=version).first()
    if target is None:
        return Response({"detail": "not found"}, status=404)
    try:
        validate_config(kind, target.data)
    except ConfigInvalid as exc:
        return Response({"detail": str(exc), "errors": exc.errors}, status=status.HTTP_400_BAD_REQUEST)
    with transaction.atomic():
        ConfigVersion.objects.filter(kind=kind, is_active=True).update(is_active=False)
        target.is_active = True
        target.save(update_fields=["is_active"])
    return Response(ConfigVersionSerializer(target).data)
