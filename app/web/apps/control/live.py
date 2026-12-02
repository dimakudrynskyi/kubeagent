"""Live state of the stand: runs reconstructed from stage events plus a snapshot of the services.

`LiveRun` is upserted from every `POST /api/control/events` (`record_stage`); `live_state` is the
body of `GET /api/control/live`. A run still `active` but silent for longer than `STALE_AFTER` is
reported as `stale` (read-time only, the row is not changed).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from django.db import transaction
from django.db.models import Q
from rest_framework.response import Response

from apps.control import proxy
from apps.control.clients import ServiceResponse, actuator_client, brain_client, runner_client
from apps.control.models import Approval, LiveRun
from apps.control.serializers import LiveRunSerializer
from apps.incidents.models import Incident

STALE_AFTER = timedelta(minutes=40)  # T_max 1800 s (ADR-025) + margin
TERMINAL = {"record_written": "done", "failed": "failed"}
META = ("experiment_id", "scenario_id", "fault_type", "target", "configuration", "llm", "mode")


@transaction.atomic
def record_stage(  # noqa: PLR0917 - mirrors the event fields
    run_id: str, stage: str, detail: Any, source: str, t: datetime, incident: Incident | None = None
) -> LiveRun:
    """Upsert the run of a stage event; safe against retries and out-of-order events."""
    run, _ = LiveRun.objects.select_for_update().get_or_create(
        run_id=run_id, defaults={"source": source, "stage": stage, "t_started": t, "t_updated": t}
    )
    entry = {"stage": stage, "t": t.isoformat(), "detail": detail, "source": source}
    if not any(e["stage"] == stage and e["detail"] == detail for e in run.stages):  # retries are dropped
        run.stages = [*run.stages, entry]
    if isinstance(detail, dict):
        for k in META:
            if not getattr(run, k) and detail.get(k):
                setattr(run, k, str(detail[k]))
    if run.status == "active":  # terminal states never go back to active
        run.stage = stage
        run.status = TERMINAL.get(stage, "active")
    if incident is not None:
        run.incident = incident
    run.t_updated = max(run.t_updated, t)
    run.save()
    return run


def live_state(now: datetime, staff: bool, snapshot_fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    window = now - timedelta(hours=24)
    runs = list(LiveRun.objects.filter(Q(status="active") | Q(t_updated__gte=window)))
    rows = []
    for r in runs:
        data = dict(LiveRunSerializer(r).data)
        if r.status == "active" and r.t_updated < now - STALE_AFTER:
            data["status"] = "stale"
        rows.append(data)
    out: dict[str, Any] = {
        "runs": rows,
        "approvals_pending": Approval.objects.filter(status="pending").count(),
        "runner": None,
        "kill_switch": None,
        "budget": None,
    }
    try:
        out["chaos_active"] = [c for c in snapshot_fn().get("chaos", []) if c.get("phase") != "Finished"]
    except Exception as exc:  # the live page must not die with the cluster
        out["chaos_active"] = []
        out["chaos_error"] = f"{type(exc).__name__}: {exc}"
    if staff:
        for key, fn in (
            ("runner", runner_client().status),
            ("kill_switch", actuator_client().get_kill_switch),
            ("budget", brain_client().budget),
        ):
            res = proxy.call(fn)
            if isinstance(res, ServiceResponse) and res.ok:
                out[key] = res.body
            else:
                body = res.data if isinstance(res, Response) else res.body
                out[key] = {
                    "error": body.get("detail", "unavailable") if isinstance(body, dict) else "unavailable"
                }
    return out
