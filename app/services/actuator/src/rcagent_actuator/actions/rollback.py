"""rollback_deployment: `kubectl rollout undo` equivalent.

The Deployment's pod template is replaced with the template of the ReplicaSet of the previous
revision (`params.to_revision` if given, else the highest revision below the current one — equal to
`before.revision - 1` when revisions are contiguous; after an earlier undo Kubernetes renumbers the
re-adopted ReplicaSet, so numbers can have gaps). The controller re-adopts that ReplicaSet and gives
it a new, highest revision number, so `after.revision` > `before.revision`.

Undo (P3 operator `roll_forward`): the same operation towards the ReplicaSet that held the template of
`before.revision`; the ReplicaSet name is recorded in "before", so the undo does not depend on
revision numbers that change on every rollout.
"""

from __future__ import annotations

from typing import Any

from rcagent_actuator.actions.base import ActionError, BaseAction, StopCheck, int_param
from rcagent_core.schemas import ActionName

ROLLOUT_TIMEOUT_S = 300


def _view(s: dict[str, Any]) -> dict[str, Any]:
    return {
        "revision": s["revision"],
        "template_hash": s["template_hash"],
        "template_digest": s["template_digest"],
        "images": s["images"],
        "env": s["env"],
    }


class RollbackDeployment(BaseAction):
    """State comparisons use `template_digest` (the Deployment's stored `spec.template` against the
    ReplicaSet templates, `pod-template-hash` ignored): it changes the moment a template patch is
    accepted, whereas the revision annotation and `template_hash` lag until the controller syncs."""

    name: ActionName = "rollback_deployment"

    def record_before(self, target: str, params: dict[str, Any]) -> dict[str, Any]:
        s = self.writer.deployment_state(target)
        current = [r for r in s["replicasets"] if r["template_digest"] == s["template_digest"]]
        if not current:
            # Without the ReplicaSet of the current template there is no deterministic roll-forward.
            raise ActionError(f"no ReplicaSet holds the current template of deployment/{target}")
        rs = max(current, key=lambda r: r["revision"])
        return {
            **_view(s),
            "revision": max(s["revision"], rs["revision"]),
            "replicaset": rs["name"],
            "replicasets": s["replicasets"],
        }

    def _target_rs(self, params: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
        rs_list: list[dict[str, Any]] = before["replicasets"]
        if "to_revision" in params:
            wanted = int_param(params, "to_revision", 0)
            matches = [r for r in rs_list if r["revision"] == wanted]
            if not matches:
                have = [r["revision"] for r in rs_list]
                raise ActionError(f"no ReplicaSet with revision {wanted} (have {have})")
            rs = matches[0]
        else:
            older = [r for r in rs_list if r["revision"] < before["revision"]]
            if not older:
                raise ActionError(
                    f"no previous revision to roll back to (current revision {before['revision']})"
                )
            rs = max(older, key=lambda r: r["revision"])
        if rs["template_digest"] == before["template_digest"]:
            raise ActionError(f"revision {rs['revision']} has the current template; nothing to roll back")
        return rs

    def validate(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> None:
        self._target_rs(params, before)

    def execute(
        self, target: str, params: dict[str, Any], before: dict[str, Any], stop: StopCheck | None = None
    ) -> dict[str, Any]:
        rs = self._target_rs(params, before)
        self.writer.patch_template_from_replicaset(target, rs["name"])
        self.writer.wait_ready(target, ROLLOUT_TIMEOUT_S)
        return {**_view(self.writer.deployment_state(target)), "replicaset": rs["name"]}

    def undo_spec(self, before: dict[str, Any]) -> dict[str, Any] | None:
        return {
            "op": self.undo_operator,
            "replicaset": before["replicaset"],
            "revision": before["revision"],
            "template_digest": before["template_digest"],
        }

    def undo(self, target: str, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        self.writer.patch_template_from_replicaset(target, before["replicaset"])
        self.writer.wait_ready(target, ROLLOUT_TIMEOUT_S)
        return {**_view(self.writer.deployment_state(target)), "replicaset": before["replicaset"]}

    def matches_before(self, target: str, before: dict[str, Any]) -> bool:
        return bool(self.writer.deployment_state(target)["template_digest"] == before["template_digest"])

    def matches_after(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> bool:
        try:
            rs = self._target_rs(params, before)
        except ActionError:
            return False  # validation would have failed before any write
        return bool(self.writer.deployment_state(target)["template_digest"] == rs["template_digest"])
