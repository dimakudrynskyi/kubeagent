from rest_framework import serializers

from apps.incidents.models import Incident


class IncidentListSerializer(serializers.ModelSerializer):  # type: ignore[type-arg]
    class Meta:
        model = Incident
        exclude = ["record"]


class IncidentDetailSerializer(serializers.ModelSerializer):  # type: ignore[type-arg]
    class Meta:
        model = Incident
        fields = "__all__"
