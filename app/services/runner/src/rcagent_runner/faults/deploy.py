"""Faulty deployment: an env misconfiguration that passes readiness but degrades requests (ADR-011).

Ground truth comes from the runner's own record (deployment, revision before), not from a chaos CR.
Cleanup restores the previous env values (the runner's equivalent of `rollout undo`).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from rcagent_core.schemas import GroundTruth, Scenario
from rcagent_runner.faults.base import FaultContext


class BadDeployFault:
    keeper_managed = False  # the fault lives in the Deployment spec; pods need no re-injection

    def __init__(self, scenario: Scenario, ctx: FaultContext) -> None:
        self.scenario = scenario
        self.ctx = ctx
        self.previous: dict[str, str | None] = {}
        self.revision_before: int | None = None
        self.revision_after: int | None = None
        self.last_ground_truth: GroundTruth | None = None
        self.cleanup_noop = False  # the last cleanup found the previous env already restored

    @property
    def env_patch(self) -> dict[str, str]:
        env: dict[str, str] = dict(self.scenario.params.get("env", {}))
        if not env:
            raise ValueError(f"{self.scenario.id}: bad_deploy needs params.env")
        return env

    def inject(self, run_id: str) -> GroundTruth:
        current = self.ctx.writer.env(self.scenario.target)
        self.revision_before = self.ctx.writer.revision(self.scenario.target)
        # remember previous values (None → the variable did not exist and must be removed on cleanup)
        self.previous = {k: current.get(k) for k in self.env_patch}
        self.revision_after = self.ctx.writer.set_env(self.scenario.target, dict(self.env_patch))
        self.last_ground_truth = GroundTruth(
            fault_type=self.scenario.fault_type,
            target=self.scenario.target,
            t_inject=datetime.now(UTC),
            params={"env": self.env_patch, "revision_after": self.revision_after},
            chaos_object=None,
            deployment_revision_before=self.revision_before,
        )
        return self.last_ground_truth

    def reinject(self, pods: list[str] | None = None) -> str | None:
        """No-op: the misconfiguration lives in the Deployment spec and survives pod restarts."""
        return None

    def is_active(self) -> bool:
        if self.revision_after is None:
            return False
        env = self.ctx.writer.env(self.scenario.target)
        return all(env.get(k) == v for k, v in self.env_patch.items())

    def cleanup(self) -> None:
        """Restore the previous env values. Idempotent: when they are already in place (the agent's
        `rollback_deployment` restored the previous template, or a repeated cleanup) nothing is
        written, so no new revision is rolled out."""
        if not self.previous:
            return
        current = self.ctx.writer.env(self.scenario.target)
        if all(current.get(k) == v for k, v in self.previous.items()):
            self.cleanup_noop = True
            return
        self.ctx.writer.set_env(self.scenario.target, dict(self.previous))

    def describe(self) -> dict[str, Any]:
        return {
            "kind": "DeploymentEnvPatch",
            "target": self.scenario.target,
            "env": self.env_patch,
            "revision_before": self.revision_before,
            "revision_after": self.revision_after,
        }
