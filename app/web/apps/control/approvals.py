"""Human approval workflow (mode `human-approve`).

Create (brain → `POST /api/control/approvals`): identity `(run_id, decision_seq)`. The same pair
again returns the stored approval (200, safe retry); a different decision while the run already has
an open (pending/deciding) approval is a 409.

Decide (staff → `/approve` or `/reject`):
1. claim: `UPDATE … SET status='deciding' WHERE pk AND status='pending' AND expires_at > now`;
   0 rows → 409 (already decided, being decided by someone else, or expired);
2. tell the brain `POST /incidents/{run_id}/approve|reject {decided_by, reason, decision_seq,
   approval_id}`;
3. brain 2xx → approved / rejected (decider, time, reason recorded);
   brain 409 with `awaiting: false` (it no longer waits for this decision) → expired, 409 passed
   through; any other failure (409 without `awaiting: false`, other 4xx passed through, 5xx /
   unreachable → 502) → back to pending, so the operator can retry until the TTL.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from apps.control import proxy
from apps.control.clients import brain_client
from apps.control.models import OPEN_STATUSES, Approval
from apps.control.serializers import ApprovalSerializer
from apps.incidents.consumers import publish

log = logging.getLogger(__name__)


def notify_decided(approval: Approval) -> None:
    publish("approval.decided", {"approval": ApprovalSerializer(approval).data})


def create(
    run_id: str, decision_seq: int, decision: dict[str, Any], policy_check: dict[str, Any] | None
) -> Response:
    Approval.expire_overdue()  # a stale pending approval must not block the next decision round
    for _ in range(2):  # one retry after a concurrent insert of the same run
        same = Approval.objects.filter(run_id=run_id, decision_seq=decision_seq).first()
        if same is not None:
            return Response(ApprovalSerializer(same).data, status=status.HTTP_200_OK)
        other = Approval.objects.filter(run_id=run_id, status__in=OPEN_STATUSES).first()
        if other is not None:
            return Response(
                {
                    "detail": f"run {run_id} already has an open approval (decision_seq "
                    f"{other.decision_seq}, {other.status})",
                    "approval": ApprovalSerializer(other).data,
                },
                status=status.HTTP_409_CONFLICT,
            )
        now = timezone.now()
        try:
            with transaction.atomic():
                approval = Approval.objects.create(
                    run_id=run_id,
                    decision_seq=decision_seq,
                    decision=decision,
                    policy_check=policy_check,
                    requested_at=now,
                    expires_at=now + timedelta(seconds=settings.APPROVAL_TTL_SECONDS),
                )
        except IntegrityError:
            continue
        data = ApprovalSerializer(approval).data
        publish("approval.requested", {"approval": data})
        return Response(data, status=status.HTTP_201_CREATED)
    return Response({"detail": "concurrent approval requests; retry"}, status=status.HTTP_409_CONFLICT)


def _claim(pk: int) -> bool:
    now = timezone.now()
    return bool(
        Approval.objects.filter(pk=pk, status="pending", expires_at__gt=now).update(status="deciding")
    )


def _release(pk: int, to: str = "pending") -> Approval:
    fields: dict[str, Any] = {"status": to}
    if to == "expired":
        fields["decided_at"] = timezone.now()
    Approval.objects.filter(pk=pk, status="deciding").update(**fields)
    return Approval.objects.get(pk=pk)


def decide(pk: int, verdict: str, user: str, reason: str) -> Response:
    Approval.expire_overdue()
    approval = Approval.objects.filter(pk=pk).first()
    if approval is None:
        return Response({"detail": "not found"}, status=status.HTTP_404_NOT_FOUND)
    if not _claim(pk):
        approval.refresh_from_db()
        return Response(
            {"detail": f"approval is {approval.status}", "approval": ApprovalSerializer(approval).data},
            status=status.HTTP_409_CONFLICT,
        )
    brain = brain_client()
    forward = brain.approve if verdict == "approved" else brain.reject
    try:
        result = proxy.call(forward, approval.run_id, user, reason, approval.decision_seq, approval.pk)
    except Exception:
        _release(pk)
        raise
    if isinstance(result, Response) or not result.ok:
        if (
            not isinstance(result, Response)
            and result.status == status.HTTP_409_CONFLICT
            and isinstance(result.body, dict)
            and result.body.get("awaiting") is False
        ):
            notify_decided(_release(pk, "expired"))
        else:
            _release(pk)
        return proxy.relay(result)
    now = timezone.now()
    final = {"status": verdict, "decided_by": user, "decided_at": now, "reason": reason}
    if not Approval.objects.filter(pk=pk, status="deciding").update(**final):
        # Only the stale-claim sweep can take a claim away (60 s past expiry, far beyond the brain
        # timeout). The brain accepted the decision, so it is recorded anyway.
        log.warning("approval %s lost its claim before the brain answered; recording %s", pk, verdict)
        Approval.objects.filter(pk=pk).update(**final)
    approval.refresh_from_db()
    notify_decided(approval)
    return Response(ApprovalSerializer(approval).data)
