from __future__ import annotations

from typing import Any, get_args

from rest_framework import serializers

from apps.control.models import ActionAudit, Approval, LiveRun
from apps.control.validation import known_llms, known_scenarios
from rcagent_core.schemas import ActionMode, Configuration


class ActionAuditSerializer(serializers.ModelSerializer):  # type: ignore[type-arg]
    incident_id = serializers.CharField(source="run_id", read_only=True)
    incident = serializers.SerializerMethodField()
    experiment_id = serializers.SerializerMethodField()

    class Meta:
        model = ActionAudit
        fields = [
            "action_id",
            "incident_id",
            "incident",
            "experiment_id",
            "seq",
            "action",
            "target",
            "params",
            "state",
            "before",
            "after",
            "undo",
            "dry_run",
            "unsafe",
            "policy_check_seq",
            "t_requested",
            "t_done",
            "t_updated",
            "error",
            "rollback",
            "undone_at_cleanup",
            "source",
            "synced_at",
        ]

    def get_incident(self, obj: ActionAudit) -> str | None:
        """run_id of the imported incident, None until its record is imported."""
        return obj.incident.run_id if obj.incident is not None else None

    def get_experiment_id(self, obj: ActionAudit) -> str | None:
        """Experiment of the linked incident (a run id alone may exist in several experiments)."""
        return obj.incident.experiment_id if obj.incident is not None else None


class LiveRunSerializer(serializers.ModelSerializer):  # type: ignore[type-arg]
    """`incident` is the primary key of the imported incident (None until its record is imported)."""

    class Meta:
        model = LiveRun
        fields = [
            "run_id",
            "source",
            "experiment_id",
            "scenario_id",
            "fault_type",
            "target",
            "configuration",
            "llm",
            "mode",
            "stage",
            "stages",
            "t_started",
            "t_updated",
            "status",
            "incident",
        ]


class ApprovalSerializer(serializers.ModelSerializer):  # type: ignore[type-arg]
    class Meta:
        model = Approval
        fields = [
            "id",
            "run_id",
            "decision_seq",
            "decision",
            "policy_check",
            "requested_at",
            "expires_at",
            "status",
            "decided_by",
            "decided_at",
            "reason",
        ]


class ApprovalCreateSerializer(serializers.Serializer):  # type: ignore[type-arg]
    """Body of brain → `POST /api/control/approvals`."""

    run_id = serializers.CharField(max_length=160)
    decision_seq = serializers.IntegerField(min_value=0)  # the brain's decision round
    decision = serializers.JSONField()
    policy_check = serializers.JSONField(required=False, allow_null=True)


class DecideSerializer(serializers.Serializer):  # type: ignore[type-arg]
    reason = serializers.CharField(max_length=500, required=False, allow_blank=True, default="")


class KillSwitchSerializer(serializers.Serializer):  # type: ignore[type-arg]
    enabled = serializers.BooleanField()
    reason = serializers.CharField(max_length=500, allow_blank=False, trim_whitespace=True)


class InjectSerializer(serializers.Serializer):  # type: ignore[type-arg]
    """Inject request. Per configuration:

    - (a) localizer only, (g) localizer + rules: no LLM is used, so `llm` must be null (the run is
      recorded with llm=null) and `mode` must be `auto` (nothing to approve or simulate);
    - (b), (full): `llm` required, any mode;
    - (v) localizer + LLM recommendation without execution: `llm` required, `mode` must be `dry-run`.
    """

    scenario_id = serializers.CharField(max_length=120)
    configuration = serializers.ChoiceField(choices=list(get_args(Configuration)))
    llm = serializers.CharField(
        max_length=64, required=False, allow_null=True, allow_blank=True, default=None
    )
    mode = serializers.ChoiceField(choices=list(get_args(ActionMode)))

    NO_LLM = ("a", "g")

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        errors: dict[str, str] = {}
        scenarios = known_scenarios()
        if attrs["scenario_id"] not in scenarios:
            errors["scenario_id"] = f"unknown scenario; known: {sorted(scenarios)}"
        conf, mode = attrs["configuration"], attrs["mode"]
        llm = attrs.get("llm") or None
        if conf in self.NO_LLM:
            if llm is not None:
                errors["llm"] = f"configuration ({conf}) uses no LLM; llm must be null"
            if mode != "auto":
                errors["mode"] = f"configuration ({conf}) runs without the agent; mode must be auto"
        else:
            if llm is None:
                errors["llm"] = f"required for configuration ({conf})"
            else:
                llms = known_llms()
                if llm not in llms:
                    errors["llm"] = f"unknown LLM configuration; known: {sorted(llms)}"
            if conf == "v" and mode != "dry-run":
                errors["mode"] = "configuration (v) recommends without executing; mode must be dry-run"
        if errors:
            raise serializers.ValidationError(errors)
        attrs["llm"] = llm
        return attrs


class StageEventSerializer(serializers.Serializer):  # type: ignore[type-arg]
    """Body of brain/runner → `POST /api/control/events`."""

    run_id = serializers.CharField(max_length=160)
    stage = serializers.CharField(max_length=64)
    detail = serializers.JSONField(required=False, default=dict)
    t = serializers.DateTimeField(required=False, allow_null=True, default=None)  # sender's clock
