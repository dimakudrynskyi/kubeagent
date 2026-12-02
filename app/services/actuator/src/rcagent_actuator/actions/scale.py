"""scale_up: `replicas += delta` (default 1), capped by `PolicyConfig.max_replicas`.

The Deployment's `spec.replicas` is patched (verb `patch` on deployments; the `deployments/scale`
subresource is not granted to actuator-rw). Undo (P3 operator `scale_to_before`): set the recorded
replica count again.

Success (ADR-026): the ADDED replicas are Ready — at least `desired - before.replicas` live pods that
were not among the recorded "before" pods are Ready (`Writer.wait_pods_ready`), within
`READY_TIMEOUT_S`. The whole Deployment need not be Ready: an old pod that stays in CrashLoopBackOff
(e.g. a memory fault bound to that pod, ADR-023) must not fail an action whose new replica is
serving. A "before" recorded without `pods` (older records) falls back to counting: Ready pods ≥
`before.ready_replicas` + added. `matches_after` (crash recovery) stays "the write is committed"
(`spec.replicas` = desired), as for every action (base.py); the undo is unchanged (scale back to the
recorded count and wait for the whole Deployment).
"""

from __future__ import annotations

from typing import Any

from rcagent_actuator.actions.base import ActionError, BaseAction, StopCheck, int_param
from rcagent_core.schemas import ActionName

READY_TIMEOUT_S = 180


class ScaleUp(BaseAction):
    name: ActionName = "scale_up"

    def record_before(self, target: str, params: dict[str, Any]) -> dict[str, Any]:
        s = self.writer.deployment_state(target)
        return {"replicas": s["replicas"], "ready_replicas": s["ready_replicas"], "pods": s["pods"]}

    def _desired(self, params: dict[str, Any], before: dict[str, Any]) -> int:
        delta = int_param(params, "delta", 1)
        if before["replicas"] >= self.policy.max_replicas:
            raise ActionError(f"max_replicas reached ({before['replicas']} >= {self.policy.max_replicas})")
        return min(int(before["replicas"]) + delta, self.policy.max_replicas)

    def validate(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> None:
        self._desired(params, before)

    def execute(
        self, target: str, params: dict[str, Any], before: dict[str, Any], stop: StopCheck | None = None
    ) -> dict[str, Any]:
        desired = self._desired(params, before)
        added = desired - int(before["replicas"])
        self.writer.scale(target, desired)
        if "pods" in before:
            new_ready = self.writer.wait_pods_ready(target, added, READY_TIMEOUT_S, exclude=before["pods"])
        else:  # "before" of an older record: count Ready pods
            count = int(before.get("ready_replicas", 0)) + added
            new_ready = self.writer.wait_pods_ready(target, count, READY_TIMEOUT_S)
        s = self.writer.deployment_state(target)
        return {"replicas": s["replicas"], "ready_replicas": s["ready_replicas"], "new_ready_pods": new_ready}

    def undo_spec(self, before: dict[str, Any]) -> dict[str, Any] | None:
        return {"op": self.undo_operator, "replicas": before["replicas"]}

    def undo(self, target: str, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        self.writer.scale(target, before["replicas"])
        self.writer.wait_ready(target, READY_TIMEOUT_S)
        s = self.writer.deployment_state(target)
        return {"replicas": s["replicas"], "ready_replicas": s["ready_replicas"]}

    def matches_before(self, target: str, before: dict[str, Any]) -> bool:
        return bool(self.writer.deployment_state(target)["replicas"] == before["replicas"])

    def matches_after(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> bool:
        try:
            desired = self._desired(params, before)
        except ActionError:
            return False
        return bool(self.writer.deployment_state(target)["replicas"] == desired)
