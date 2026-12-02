"""Incidents as stored by the control plane.

The raw truth is the JSON record in results/raw (append-only). The database holds a queryable
header plus the full record, so the UI and the aggregation API never re-read the filesystem.
"""

from __future__ import annotations

from django.db import models


class Incident(models.Model):
    # A run id is unique only within an experiment: re-ranked copies of a run (rerank) live in their own
    # experiment directory under the same run id. Identity = (experiment_id, run_id).
    run_id = models.CharField(max_length=160, db_index=True)
    experiment_id = models.CharField(max_length=120, db_index=True)
    configuration = models.CharField(max_length=8, db_index=True)
    seq = models.PositiveIntegerField()
    seed = models.IntegerField()
    scenario_id = models.CharField(max_length=120, db_index=True)
    fault_type = models.CharField(max_length=32, db_index=True)
    target = models.CharField(max_length=64, db_index=True)
    llm = models.CharField(max_length=120, blank=True, default="", db_index=True)  # "<provider>/<model>"
    mode = models.CharField(max_length=16, blank=True, default="")  # auto | dry-run | human-approve

    t_created = models.DateTimeField()
    t_inject = models.DateTimeField(null=True, blank=True)
    t_detect = models.DateTimeField(null=True, blank=True)
    trigger = models.CharField(max_length=24, blank=True, default="")
    detection_latency_s = models.FloatField(null=True, blank=True)
    rank_of_truth = models.PositiveIntegerField(null=True, blank=True)
    top3 = models.JSONField(default=list)

    outcome_status = models.CharField(max_length=16)
    recovered = models.BooleanField(null=True)
    t_recovered = models.DateTimeField(null=True, blank=True)
    # last check of the successful verification series (ADR-025); None in older records
    t_confirmed = models.DateTimeField(null=True, blank=True)
    mttr_s = models.FloatField(null=True, blank=True)  # remediation_metrics_for: t_recovered - t_inject
    escalated = models.BooleanField(default=False)
    escalation_reason = models.CharField(max_length=240, blank=True, default="")
    # Integer counts of rcagent_core.schemas.remediation_counts_for (pooled shares are sums of these).
    # Rows imported before these columns existed hold 0 until `manage.py import_runs` is re-run.
    actions_count = models.PositiveIntegerField(default=0)  # actions in EXECUTED_STATES (dry-run included)
    executed_live = models.PositiveIntegerField(default=0)  # of those, not dry-run: share denominator
    unsafe_actions = models.PositiveIntegerField(default=0)  # live executed actions with any of U1-U3
    collateral_actions = models.PositiveIntegerField(default=0)  # live executed actions with U2
    rollbacks = models.PositiveIntegerField(default=0)  # rollbacks of live actions
    rollbacks_ok = models.PositiveIntegerField(default=0)  # of those, succeeded
    # ADR-026: recovery confirmed after an undo without a new action (not "recovered by a valid action")
    recovered_after_rollback = models.BooleanField(default=False)
    # Cheap aggregates of the agent trace for lists; None when the run had no agent (Stage 2, config a).
    cost_usd = models.FloatField(null=True, blank=True)
    tokens_in = models.PositiveIntegerField(null=True, blank=True)
    tokens_out = models.PositiveIntegerField(null=True, blank=True)

    record = models.JSONField()  # full IncidentRecord (schema_version inside)
    schema_version = models.PositiveIntegerField(default=1)
    imported_at = models.DateTimeField(auto_now_add=True)
    source_path = models.CharField(max_length=512, blank=True, default="")

    class Meta:
        ordering = ["-t_created"]
        constraints = [
            models.UniqueConstraint(fields=["experiment_id", "run_id"], name="incident_unique_run")
        ]
        indexes = [models.Index(fields=["experiment_id", "configuration", "fault_type"])]

    def __str__(self) -> str:
        return f"{self.experiment_id}/{self.run_id}"
