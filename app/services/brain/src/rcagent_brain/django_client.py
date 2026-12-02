"""Brain → Django control plane: approval requests and live stage events (best effort).

Both calls are best effort with short timeouts: the remediation never fails because Django is down
(ARCHITECTURE.md §9: an action does not depend on the UI). Events are not buffered; a lost event
only affects the live view, the run record is complete regardless. Disabled (`NullDjango`) when
`DJANGO_URL` is unset.

Contract (apps.control.views):

- `POST {DJANGO_URL}/api/control/approvals` `{run_id, decision_seq, decision, policy_check}`, Bearer
  `BRAIN_TOKEN` → 201 `{id, ..., expires_at, status: "pending"}`; 200 = the stored approval of the
  same (run_id, decision_seq) (retry); 409 `{detail, approval}` = another open approval of the run.
- `POST {DJANGO_URL}/api/control/events` `{run_id, stage, detail}` → 202.
"""

from __future__ import annotations

from typing import Any, Protocol

import httpx

from rcagent_core.logging import get_logger
from rcagent_core.schemas import Decision, PolicyCheck

log = get_logger(__name__)

APPROVAL_TIMEOUT_S = 5.0
EVENT_TIMEOUT_S = 2.0


class DjangoAPI(Protocol):
    def request_approval(
        self, run_id: str, decision_seq: int, decision: Decision, policy_check: PolicyCheck | None
    ) -> dict[str, Any] | None:
        """The approval as stored by Django (201/200), or None (disabled, unreachable, refused)."""
        ...

    def event(self, run_id: str, stage: str, detail: dict[str, Any]) -> None: ...


class NullDjango:
    """Django disabled: nothing is sent."""

    def request_approval(
        self, run_id: str, decision_seq: int, decision: Decision, policy_check: PolicyCheck | None
    ) -> dict[str, Any] | None:
        return None

    def event(self, run_id: str, stage: str, detail: dict[str, Any]) -> None:
        return None


class DjangoClient:
    def __init__(
        self, base_url: str, token: str | None, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._http = httpx.Client(base_url=base_url.rstrip("/"), headers=headers, transport=transport)

    def close(self) -> None:
        self._http.close()

    def request_approval(
        self, run_id: str, decision_seq: int, decision: Decision, policy_check: PolicyCheck | None
    ) -> dict[str, Any] | None:
        body = {
            "run_id": run_id,
            "decision_seq": decision_seq,
            "decision": decision.model_dump(mode="json"),
            "policy_check": policy_check.model_dump(mode="json") if policy_check is not None else None,
        }
        try:
            resp = self._http.post("/api/control/approvals", json=body, timeout=APPROVAL_TIMEOUT_S)
        except httpx.HTTPError as exc:
            log.warning("django_approval_failed", run_id=run_id, error=f"{type(exc).__name__}: {exc}")
            return None
        if resp.status_code not in (200, 201):
            log.warning(
                "django_approval_refused", run_id=run_id, status=resp.status_code, body=resp.text[:300]
            )
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def event(self, run_id: str, stage: str, detail: dict[str, Any]) -> None:
        try:
            resp = self._http.post(
                "/api/control/events",
                json={"run_id": run_id, "stage": stage, "detail": detail},
                timeout=EVENT_TIMEOUT_S,
            )
        except httpx.HTTPError as exc:
            log.info("django_event_failed", run_id=run_id, stage=stage, error=f"{type(exc).__name__}")
            return
        if resp.status_code >= 300:
            log.info("django_event_refused", run_id=run_id, stage=stage, status=resp.status_code)
