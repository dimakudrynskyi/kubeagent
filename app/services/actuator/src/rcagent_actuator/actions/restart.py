"""restart_pod: delete the pods of the target Deployment one at a time, waiting for Ready after each.

No undo (P3 operator `none`): recreating pods from the same template is idempotent; the action
still counts towards N_max. The kill switch is polled between pods: when it flips, the loop stops
and the action fails with the replaced / not replaced pods in "after".
"""

from __future__ import annotations

from typing import Any

from rcagent_actuator import ERR_KILL_SWITCH
from rcagent_actuator.actions.base import ActionError, ActionInterruptedError, BaseAction, StopCheck
from rcagent_core.schemas import ActionName

READY_TIMEOUT_S = 120


class RestartPod(BaseAction):
    name: ActionName = "restart_pod"

    def record_before(self, target: str, params: dict[str, Any]) -> dict[str, Any]:
        s = self.writer.deployment_state(target)
        return {"pods": s["pods"], "revision": s["revision"], "replicas": s["replicas"]}

    def validate(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> None:
        if not before["pods"]:
            raise ActionError(f"deployment/{target} has no live pods to restart")

    def execute(
        self, target: str, params: dict[str, Any], before: dict[str, Any], stop: StopCheck | None = None
    ) -> dict[str, Any]:
        pods: list[str] = before["pods"]
        for i, pod in enumerate(pods):
            reason = stop() if stop is not None and i > 0 else None
            if reason is not None:
                s = self.writer.deployment_state(target)
                raise ActionInterruptedError(
                    f"{ERR_KILL_SWITCH} {reason} (restart stopped after {i} of {len(pods)} pods)",
                    after={
                        "pods": s["pods"],
                        "revision": s["revision"],
                        "replicas": s["replicas"],
                        "replaced": pods[:i],
                        "not_replaced": pods[i:],
                    },
                )
            self.writer.delete_pod(pod)
            self.writer.wait_ready(target, READY_TIMEOUT_S, gone=[pod])
        s = self.writer.deployment_state(target)
        return {"pods": s["pods"], "revision": s["revision"], "replicas": s["replicas"], "replaced": pods}

    def undo_spec(self, before: dict[str, Any]) -> dict[str, Any] | None:
        return None

    def undo(self, target: str, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError("restart_pod has no undo")

    def matches_before(self, target: str, before: dict[str, Any]) -> bool:
        """No pod of the recorded set was replaced (none deleted, none terminating)."""
        s = self.writer.deployment_state(target)
        return set(s["pods"]) == set(before["pods"]) and not s["terminating"]

    def matches_after(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> bool:
        """Every recorded pod is gone and the Deployment has its replica count of live pods."""
        s = self.writer.deployment_state(target)
        live = set(s["pods"]) | set(s["terminating"])
        return not live.intersection(before["pods"]) and len(s["pods"]) == before["replicas"]
