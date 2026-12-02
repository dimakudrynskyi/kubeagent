"""Control endpoints of the UI (staff only) and the service callbacks (bearer service tokens).

Staff → services: kill switch (actuator), inject / cleanup / status (runner), approve / reject and
budget (brain). Services → Django: approvals (brain) and stage events (brain, runner). How service
answers map to responses (pass-through vs 502): `apps.control.proxy`.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import django_filters
from django.conf import settings
from django.utils import timezone
from pydantic import ValidationError
from rest_framework import generics, status
from rest_framework.authentication import SessionAuthentication, TokenAuthentication
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import BasePermission, IsAdminUser
from rest_framework.request import Request
from rest_framework.response import Response

from apps.cluster.snapshot import build_snapshot
from apps.control import approvals, proxy
from apps.control.clients import ServiceResponse, actuator_client, brain_client, runner_client
from apps.control.live import live_state, record_stage
from apps.control.models import ActionAudit, Approval
from apps.control.permissions import BearerChallenge, BrainOrRunnerToken, service_of
from apps.control.serializers import (
    ActionAuditSerializer,
    ApprovalCreateSerializer,
    ApprovalSerializer,
    DecideSerializer,
    InjectSerializer,
    KillSwitchSerializer,
    StageEventSerializer,
)
from apps.control.validation import ConfigUnavailable, load_scenarios
from apps.incidents.consumers import publish
from apps.incidents.importer import import_file
from apps.incidents.models import Incident
from rcagent_core.schemas import Decision, PolicyCheck

log = logging.getLogger(__name__)
SERVICE_AUTH = [BearerChallenge]
MIXED_AUTH = [BearerChallenge, SessionAuthentication, TokenAuthentication]


# ---------------------------------------------------------------------------- kill switch


@api_view(["GET", "POST"])
@permission_classes([IsAdminUser])
def kill_switch_view(request: Request) -> Response:
    """GET: actuator state. POST {enabled, reason}: reason required; changed_by = the staff user."""
    client = actuator_client()
    if request.method == "GET":
        return proxy.relay(proxy.call(client.get_kill_switch))
    body = KillSwitchSerializer(data=request.data)
    body.is_valid(raise_exception=True)
    result = proxy.call(
        client.set_kill_switch,
        body.validated_data["enabled"],
        body.validated_data["reason"],
        request.user.get_username(),
    )
    if isinstance(result, ServiceResponse) and result.ok:
        publish("kill_switch.changed", {"kill_switch": result.body})
    return proxy.relay(result)


# ---------------------------------------------------------------------------- runner


@api_view(["GET"])
def scenarios_view(request: Request) -> Response:
    """The fault scenarios of configs/scenarios.yaml: [{id, fault_type, target, params}]."""
    try:
        return Response(load_scenarios())
    except ConfigUnavailable as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


@api_view(["POST"])
@permission_classes([IsAdminUser])
def inject_view(request: Request) -> Response:
    """{scenario_id, configuration, llm, mode} → runner POST /runs (409 when a run is active)."""
    body = InjectSerializer(data=request.data)
    try:
        body.is_valid(raise_exception=True)
    except ConfigUnavailable as exc:
        return Response({"detail": str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    d = body.validated_data
    return proxy.relay(
        proxy.call(runner_client().start_run, d["scenario_id"], d["configuration"], d["llm"], d["mode"])
    )


@api_view(["POST"])
@permission_classes([IsAdminUser])
def cleanup_view(request: Request) -> Response:
    return proxy.relay(proxy.call(runner_client().cleanup))


@api_view(["GET"])
@permission_classes([IsAdminUser])
def runner_status_view(request: Request) -> Response:
    return proxy.relay(proxy.call(runner_client().status))


@api_view(["GET"])
@permission_classes([IsAdminUser])
def budget_view(request: Request) -> Response:
    return proxy.relay(proxy.call(brain_client().budget))


# ---------------------------------------------------------------------------- audit


class AuditFilter(django_filters.FilterSet):  # type: ignore[misc]
    incident = django_filters.CharFilter(field_name="run_id")
    action = django_filters.CharFilter(field_name="action")
    state = django_filters.CharFilter(field_name="state")
    since = django_filters.IsoDateTimeFilter(field_name="t_updated", lookup_expr="gte")

    class Meta:
        model = ActionAudit
        fields = ["incident", "action", "state", "since"]


class AuditListView(generics.ListAPIView):  # type: ignore[type-arg]
    """GET /api/control/audit?incident=&action=&state=&since= (paginated, newest first)."""

    queryset = ActionAudit.objects.select_related("incident").all()
    serializer_class = ActionAuditSerializer
    permission_classes = [IsAdminUser]
    filterset_class = AuditFilter
    ordering_fields = ["t_requested", "t_updated", "seq"]


# ---------------------------------------------------------------------------- approvals


class StaffReadBrainCreate(BasePermission):
    def has_permission(self, request: Request, view: Any) -> bool:
        if request.method == "POST":
            return service_of(request, ("brain",)) is not None
        return bool(request.user and request.user.is_staff)


@api_view(["GET", "POST"])
@authentication_classes(MIXED_AUTH)
@permission_classes([StaffReadBrainCreate])
def approvals_view(request: Request) -> Response:
    """GET (staff): approvals, `?status=&run_id=`. POST (brain token): {run_id, decision_seq,
    decision, policy_check?} → 201 new; 200 the stored one for the same (run_id, decision_seq);
    409 when the run has another open approval (see `apps.control.approvals`)."""
    if request.method == "GET":
        Approval.expire_overdue()
        qs = Approval.objects.all()
        if s := request.query_params.get("status"):
            qs = qs.filter(status=s)
        if run_id := request.query_params.get("run_id"):
            qs = qs.filter(run_id=run_id)
        return Response(ApprovalSerializer(qs[:200], many=True).data)

    body = ApprovalCreateSerializer(data=request.data)
    body.is_valid(raise_exception=True)
    d = body.validated_data
    try:
        decision = Decision.model_validate(d["decision"]).model_dump(mode="json")
        check = d.get("policy_check")
        policy_check = (
            PolicyCheck.model_validate(check).model_dump(mode="json") if check is not None else None
        )
    except ValidationError as exc:
        return Response({"detail": f"invalid decision or policy_check: {exc}"}, status=400)
    return approvals.create(d["run_id"], d["decision_seq"], decision, policy_check)


@api_view(["GET"])
@permission_classes([IsAdminUser])
def approval_detail_view(request: Request, pk: int) -> Response:
    Approval.expire_overdue()
    approval = Approval.objects.filter(pk=pk).first()
    if approval is None:
        return Response({"detail": "not found"}, status=status.HTTP_404_NOT_FOUND)
    return Response(ApprovalSerializer(approval).data)


def _decide(request: Request, pk: int, verdict: str) -> Response:
    body = DecideSerializer(data=request.data)
    body.is_valid(raise_exception=True)
    return approvals.decide(pk, verdict, request.user.get_username(), body.validated_data["reason"])


@api_view(["POST"])
@permission_classes([IsAdminUser])
def approve_view(request: Request, pk: int) -> Response:
    return _decide(request, pk, "approved")


@api_view(["POST"])
@permission_classes([IsAdminUser])
def reject_view(request: Request, pk: int) -> Response:
    return _decide(request, pk, "rejected")


# ---------------------------------------------------------------------------- service events


def _record_file(path: str) -> Path | None:
    """The record file a `record_written` event names, if it lies under RESULTS_DIR/raw.

    The runner may see the results volume at another mount point, so besides the path as given
    (absolute, or relative to RESULTS_DIR or its parent) the `<experiment>/<file>` tail is tried
    under RESULTS_DIR/raw. Anything resolving outside RESULTS_DIR/raw is refused.
    """
    base = Path(settings.RESULTS_DIR)
    raw_dir = (base / "raw").resolve()
    given = Path(path)
    candidates = [given] if given.is_absolute() else [base / given, base.parent / given]
    if len(given.parts) >= 2:
        candidates.append(raw_dir / given.parent.name / given.name)
    for cand in candidates:
        resolved = Path(cand).resolve()
        if resolved.is_relative_to(raw_dir) and resolved.suffix == ".json" and resolved.is_file():
            return resolved
    return None


def _import_written_record(detail: Any) -> tuple[dict[str, Any], Incident | None]:
    """Best effort: import the record of a `record_written` event; never fails the request.

    Returns the response fields and the imported incident (None on failure). The incident is returned
    as an object because a run id alone does not identify it: the identity is (experiment_id, run_id).
    """
    path = detail.get("path") if isinstance(detail, dict) else None
    if not isinstance(path, str) or not path:
        return {"imported": None, "import_error": "detail.path missing"}, None
    found = _record_file(path)
    if found is None:
        log.warning("record_written: %s not found under RESULTS_DIR/raw", path)
        return {"imported": None, "import_error": f"{path} not found under RESULTS_DIR/raw"}, None
    try:
        incident, _ = import_file(found)
    except Exception as exc:
        log.exception("record_written: import of %s failed", found)
        return {"imported": None, "import_error": f"{type(exc).__name__}: {str(exc)[:300]}"}, None
    return {"imported": incident.run_id}, incident


@api_view(["POST"])
@authentication_classes(SERVICE_AUTH)
@permission_classes([BrainOrRunnerToken])
def events_view(request: Request) -> Response:
    """{run_id, stage, detail?, t?} from the brain or runner → `incident.stage` on the events group.

    Broadcast payload: `{kind: "incident.stage", run_id, stage, detail, source: "brain"|"runner",
    t}`; `t` is the sender's `t` when given, else the server time of receipt (ISO 8601, UTC).

    Stage vocabulary (not enforced, so a new stage never breaks a service):
    - runner: queued, baseline, injected, detecting, detected, ranked, remediating, cleanup,
      record_written, failed;
    - brain: slo_before, deciding, policy, awaiting_approval, acting, verifying, rollback, done.

    `record_written` with `detail.path` (the record file) imports that record BEFORE the event is
    broadcast, so a UI refetch on that event finds the incident (best effort: a failed import is
    logged and reported in the response as `import_error`; the event is broadcast anyway).
    """
    body = StageEventSerializer(data=request.data)
    body.is_valid(raise_exception=True)
    d = body.validated_data
    source = service_of(request, ("brain", "runner"))
    t = (d["t"] or timezone.now()).astimezone(UTC).isoformat()
    result: dict[str, Any] = {"ok": True}
    incident: Incident | None = None
    if d["stage"] == "record_written":
        fields, incident = _import_written_record(d["detail"])
        result |= fields
    try:
        record_stage(
            d["run_id"],
            d["stage"],
            d["detail"],
            source or "",  # the permission class guarantees a service token
            datetime.fromisoformat(t),
            incident=incident,
        )
    except Exception:  # the live view must never block the broadcast
        log.exception("live run upsert failed for %s", d["run_id"])
    publish(
        "incident.stage",
        {"run_id": d["run_id"], "stage": d["stage"], "detail": d["detail"], "source": source, "t": t},
    )
    return Response(result, status=status.HTTP_202_ACCEPTED)


@api_view(["GET"])
def live_view(request: Request) -> Response:
    """Runs of the last 24 h (plus all active ones), the runner / kill switch / budget state (staff
    only, else null), pending approvals and the active chaos experiments of the cluster."""
    return Response(live_state(timezone.now(), request.user.is_staff, build_snapshot))
