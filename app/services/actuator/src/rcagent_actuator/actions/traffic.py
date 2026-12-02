"""traffic_limit: rate-limit the user traffic entering `frontend` at the Envoy `frontend-proxy`.

The proxy does not hot-reload: its container substitutes the ConfigMap key `rate_limit_rps` of
`frontend-proxy-config` (default "100000" = unlimited) into a static envoy.yaml at start. So the
action patches the key and rollout-restarts Deployment `frontend-proxy`, waiting for Ready. Undo (P3
operator `remove_limit`): restore the recorded value and restart again.

Only `frontend` can be limited (the proxy fronts it); any other target fails before any write.
"""

from __future__ import annotations

from typing import Any

from rcagent_actuator.actions.base import ActionError, BaseAction, StopCheck, int_param
from rcagent_core.schemas import ActionName

LIMITED_SERVICE = "frontend"
PROXY_DEPLOYMENT = "frontend-proxy"
PROXY_CONFIGMAP = "frontend-proxy-config"
RPS_KEY = "rate_limit_rps"
READY_TIMEOUT_S = 120


class TrafficLimit(BaseAction):
    name: ActionName = "traffic_limit"

    def record_before(self, target: str, params: dict[str, Any]) -> dict[str, Any]:
        value = self.writer.get_configmap_value(PROXY_CONFIGMAP, RPS_KEY)
        if value is None:
            raise ActionError(f"configmap/{PROXY_CONFIGMAP} has no key {RPS_KEY!r}")
        proxy = self.writer.deployment_state(PROXY_DEPLOYMENT)
        return {
            RPS_KEY: value,
            "proxy_restarted_at": proxy["restarted_at"],
            "proxy_pods": proxy["pods"],
        }

    def _rps(self, target: str, params: dict[str, Any]) -> int:
        if target != LIMITED_SERVICE:
            raise ActionError(
                f"traffic_limit applies only to {LIMITED_SERVICE!r} (fronted by {PROXY_DEPLOYMENT}), "
                f"got target {target!r}"
            )
        return int_param(params, "rps", self.policy.traffic_limit_rps)

    def _apply(self, value: str) -> dict[str, Any]:
        self.writer.patch_configmap(PROXY_CONFIGMAP, {RPS_KEY: value})
        self.writer.rollout_restart(PROXY_DEPLOYMENT)
        self.writer.wait_ready(PROXY_DEPLOYMENT, READY_TIMEOUT_S)
        proxy = self.writer.deployment_state(PROXY_DEPLOYMENT)
        return {
            RPS_KEY: self.writer.get_configmap_value(PROXY_CONFIGMAP, RPS_KEY),
            "proxy_restarted_at": proxy["restarted_at"],
            "proxy_pods": proxy["pods"],
        }

    def validate(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> None:
        self._rps(target, params)

    def execute(
        self, target: str, params: dict[str, Any], before: dict[str, Any], stop: StopCheck | None = None
    ) -> dict[str, Any]:
        rps = self._rps(target, params)
        return self._apply(str(rps))

    def undo_spec(self, before: dict[str, Any]) -> dict[str, Any] | None:
        return {"op": self.undo_operator, RPS_KEY: before[RPS_KEY]}

    def undo(self, target: str, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
        return self._apply(str(before[RPS_KEY]))

    def untouched(self, target: str, before: dict[str, Any]) -> bool:
        """ConfigMap at the "before" value AND the proxy not restarted since "before". A crash after
        the ConfigMap restore but before the restart leaves Envoy limiting with the old value, so a
        matching ConfigMap alone must not skip the undo (restore + restart is idempotent)."""
        if not self.matches_before(target, before):
            return False
        restarted_at = self.writer.deployment_state(PROXY_DEPLOYMENT)["restarted_at"]
        return bool(restarted_at == before["proxy_restarted_at"])

    def matches_before(self, target: str, before: dict[str, Any]) -> bool:
        return bool(self.writer.get_configmap_value(PROXY_CONFIGMAP, RPS_KEY) == before[RPS_KEY])

    def matches_after(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> bool:
        """The limit is in the ConfigMap AND the proxy was restarted since "before" (only a restart
        makes Envoy read it)."""
        try:
            rps = self._rps(target, params)
        except ActionError:
            return False
        if self.writer.get_configmap_value(PROXY_CONFIGMAP, RPS_KEY) != str(rps):
            return False
        return bool(
            self.writer.deployment_state(PROXY_DEPLOYMENT)["restarted_at"] != before["proxy_restarted_at"]
        )
