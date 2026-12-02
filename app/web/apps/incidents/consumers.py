"""WebSocket `/ws/events/`: the control plane pushes incident and control events to the UI.

One socket, two groups: every authenticated user joins `events`; staff also join `control`.
Every message is a JSON object `{"kind": <one of EVENT_KINDS>, ...payload}`:

- `incident.stage`       {run_id, stage, detail, source}   brain/runner via POST /api/control/events
                                                           (group `events`)
- `action.updated`       {action: <ActionAudit row>}        sync_audit, when a row is created/changed
- `approval.requested`   {approval: <Approval>}             brain via POST /api/control/approvals
- `approval.decided`     {approval: <Approval>}             approve / reject / expiry
- `kill_switch.changed`  {kill_switch: <actuator state>}    staff POST /api/control/kill-switch
  (the last four: group `control`, staff only)
"""

from __future__ import annotations

import json
import logging
from typing import Any

from asgiref.sync import async_to_sync
from channels.generic.websocket import AsyncJsonWebsocketConsumer
from channels.layers import get_channel_layer

GROUP = "events"
CONTROL_GROUP = "control"
CONTROL_KINDS = frozenset({"action.updated", "approval.requested", "approval.decided", "kill_switch.changed"})
EVENT_KINDS = CONTROL_KINDS | {"incident.stage"}
log = logging.getLogger(__name__)


class EventsConsumer(AsyncJsonWebsocketConsumer):  # type: ignore[misc]
    async def connect(self) -> None:
        user = self.scope.get("user")
        if user is None or not user.is_authenticated:
            await self.close(code=4401)
            return
        await self.channel_layer.group_add(GROUP, self.channel_name)
        if user.is_staff:
            await self.channel_layer.group_add(CONTROL_GROUP, self.channel_name)
        await self.accept()

    async def disconnect(self, code: int) -> None:
        await self.channel_layer.group_discard(GROUP, self.channel_name)
        await self.channel_layer.group_discard(CONTROL_GROUP, self.channel_name)

    async def broadcast(self, event: dict[str, Any]) -> None:
        await self.send(text_data=json.dumps(event["payload"]))


def publish(kind: str, payload: dict[str, Any]) -> None:
    """Send an event to every connected UI client (no-op when no channel layer is configured).

    Best effort: events only refresh the UI (the database is the truth), so a channel-layer failure
    (e.g. Redis down) is logged and never fails the request or command that emitted the event.
    """
    if kind not in EVENT_KINDS:
        raise ValueError(f"unknown event kind {kind!r}")
    layer = get_channel_layer()
    if layer is None:
        return
    group = CONTROL_GROUP if kind in CONTROL_KINDS else GROUP
    try:
        async_to_sync(layer.group_send)(group, {"type": "broadcast", "payload": {"kind": kind, **payload}})
    except Exception:
        log.exception("event publish failed: %s", kind)
