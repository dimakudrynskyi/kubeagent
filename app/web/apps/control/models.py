"""Control-plane state of Stage 3: the action audit mirror, human approvals, sync cursors.

`ActionAudit` mirrors the actuator's action table for the UI. Two sources feed it: imported run
records (`source="record"`, immutable and complete, including rollbacks) and `manage.py sync_audit`
pulling the actuator (`source="actuator"`, live while an incident runs). The newest version of a row
wins (`t_updated`); on a tie the record wins.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

SOURCES = (("record", "Run record"), ("actuator", "Actuator"))
APPROVAL_STATUSES = (
    ("pending", "Pending"),
    ("deciding", "Deciding"),  # claimed by one operator while the brain is being told
    ("approved", "Approved"),
    ("rejected", "Rejected"),
    ("expired", "Expired"),
)
OPEN_STATUSES = ("pending", "deciding")
# A `deciding` claim lives at most one brain call (15 s); one still open this long after expiry was
# left by a crashed process and is expired by the sweep.
STALE_DECIDING = timedelta(seconds=60)


class ActionAudit(models.Model):
    action_id = models.CharField(max_length=64, unique=True)
    incident = models.ForeignKey(
        "incidents.Incident", null=True, blank=True, on_delete=models.SET_NULL, related_name="audit"
    )
    # The actuator's `incident_id` (= the run id). The FK above is set when that incident is imported.
    run_id = models.CharField(max_length=160, db_index=True)
    seq = models.PositiveIntegerField()
    action = models.CharField(max_length=32, db_index=True)
    target = models.CharField(max_length=64, db_index=True)
    params = models.JSONField(default=dict)
    state = models.CharField(max_length=16, db_index=True)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    undo = models.JSONField(null=True, blank=True)
    dry_run = models.BooleanField(default=False)
    unsafe = models.JSONField(default=list)  # ["U1", "U2", "U3"] subset
    policy_check_seq = models.PositiveIntegerField(null=True, blank=True)
    t_requested = models.DateTimeField(db_index=True)
    t_done = models.DateTimeField(null=True, blank=True)
    # Latest timestamp visible in the row (requested / before recorded / done / rollback end): the
    # actuator's own `t_updated` is not exposed, this lower bound of it is the sync cursor.
    t_updated = models.DateTimeField(db_index=True)
    error = models.TextField(blank=True, default="")
    rollback = models.JSONField(null=True, blank=True)  # RollbackRecord
    # Undone by the stand cleanup after the run (`cleanup.undone_actions`), not by the method's rollback:
    # `state` is then `rolled_back` while the run record itself keeps `done`.
    undone_at_cleanup = models.BooleanField(default=False)
    source = models.CharField(max_length=16, choices=SOURCES)
    synced_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-t_requested", "-seq"]

    def __str__(self) -> str:
        return f"{self.run_id}#{self.seq} {self.action} {self.target} [{self.state}]"


def default_expiry() -> datetime:
    return timezone.now() + timedelta(seconds=settings.APPROVAL_TTL_SECONDS)


_default_expiry = default_expiry  # referenced by migration 0001


class Approval(models.Model):
    """A decision of the agent waiting for a human (mode `human-approve`).

    Identity: `(run_id, decision_seq)`, where `decision_seq` is the brain's decision round. At most
    one approval per run is open (`pending` or `deciding`). Status flow:
    pending -> deciding (claimed by one operator) -> approved | rejected, or back to pending when the
    brain call fails; pending -> expired (TTL, lazily on read / `expire_approvals` / `control_loop`).
    """

    run_id = models.CharField(max_length=160, db_index=True)
    decision_seq = models.PositiveIntegerField(default=0)
    decision = models.JSONField()  # rcagent_core.schemas.Decision
    policy_check = models.JSONField(null=True, blank=True)  # rcagent_core.schemas.PolicyCheck
    requested_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(default=default_expiry)
    status = models.CharField(max_length=16, choices=APPROVAL_STATUSES, default="pending", db_index=True)
    decided_by = models.CharField(max_length=150, blank=True, default="")
    decided_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=500, blank=True, default="")

    class Meta:
        ordering = ["-requested_at"]
        constraints = [
            models.UniqueConstraint(fields=["run_id", "decision_seq"], name="approval_unique_decision"),
            models.UniqueConstraint(
                fields=["run_id"],
                condition=models.Q(status__in=OPEN_STATUSES),
                name="approval_one_open_per_run",
            ),
        ]

    def __str__(self) -> str:
        return f"approval {self.pk} {self.run_id}#{self.decision_seq} [{self.status}]"

    @classmethod
    def expire_overdue(cls) -> int:
        """Expire overdue pending approvals (and stale `deciding` claims); each newly expired one is
        published as `approval.decided`. Returns how many changed."""
        from apps.control.approvals import notify_decided  # noqa: PLC0415 - serializers import models

        now = timezone.now()
        overdue = models.Q(status="pending", expires_at__lte=now) | models.Q(
            status="deciding", expires_at__lte=now - STALE_DECIDING
        )
        changed = 0
        for pk in cls.objects.filter(overdue).values_list("pk", flat=True):
            # conditional per row: a concurrent claim or decision wins over the sweep
            if cls.objects.filter(models.Q(pk=pk) & overdue).update(status="expired", decided_at=now):
                changed += 1
                notify_decided(cls.objects.get(pk=pk))
        return changed


class SyncCursor(models.Model):
    """Where an incremental pull from a service stopped (e.g. `actuator-actions`)."""

    name = models.CharField(max_length=64, unique=True)
    cursor = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return f"{self.name} @ {self.cursor}"


LIVE_STATUSES = [("active", "active"), ("done", "done"), ("failed", "failed")]


class LiveRun(models.Model):
    """A run as seen through stage events (spec §4.1): the server's only memory of 'what is running now'."""

    run_id = models.CharField(max_length=160, unique=True)
    source = models.CharField(max_length=16)
    experiment_id = models.CharField(max_length=120, blank=True, default="")
    scenario_id = models.CharField(max_length=120, blank=True, default="")
    fault_type = models.CharField(max_length=32, blank=True, default="")
    target = models.CharField(max_length=64, blank=True, default="")
    configuration = models.CharField(max_length=8, blank=True, default="")
    llm = models.CharField(max_length=120, blank=True, default="")
    mode = models.CharField(max_length=16, blank=True, default="")
    stage = models.CharField(max_length=64)
    stages = models.JSONField(default=list)  # [{stage, t, detail, source}]
    t_started = models.DateTimeField()
    t_updated = models.DateTimeField(db_index=True)
    status = models.CharField(max_length=8, choices=LIVE_STATUSES, default="active", db_index=True)
    incident = models.ForeignKey(
        "incidents.Incident", null=True, blank=True, on_delete=models.SET_NULL, related_name="live_runs"
    )

    class Meta:
        ordering = ["-t_updated"]

    def __str__(self) -> str:
        return f"live {self.run_id} {self.stage} [{self.status}]"
