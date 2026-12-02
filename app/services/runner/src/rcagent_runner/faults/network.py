"""Network delay via Chaos Mesh NetworkChaos."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from rcagent_core.schemas import GroundTruth, Scenario
from rcagent_runner.chaos import RUN_ANNOTATION, RUN_LABEL, run_label
from rcagent_runner.faults.base import FaultContext
from rcagent_runner.faults.stress import chaos_name, pod_selector

KIND = "NetworkChaos"


def build_network_body(
    scenario: Scenario, name: str, namespace: str, run_id: str, pods: list[str] | None = None
) -> dict[str, Any]:
    p = scenario.params
    body: dict[str, Any] = {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": KIND,
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {RUN_LABEL: run_label(run_id)},
            "annotations": {RUN_ANNOTATION: run_id},
        },
        "spec": {
            "action": p.get("action", "delay"),
            "mode": p.get("mode", "one"),
            "selector": pod_selector(scenario.target, namespace, pods),
            "direction": p.get("direction", "to"),
            "delay": {
                "latency": p.get("delay", {}).get("latency", "500ms"),
                "jitter": p.get("delay", {}).get("jitter", "100ms"),
                "correlation": str(p.get("delay", {}).get("correlation", "25")),
            },
        },
    }
    if "duration" in p:
        body["spec"]["duration"] = p["duration"]
    return body


class NetDelayFault:
    def __init__(self, scenario: Scenario, ctx: FaultContext) -> None:
        self.scenario = scenario
        self.ctx = ctx
        self.name: str | None = None
        self.last_ground_truth: GroundTruth | None = None
        self.run_id: str | None = None
        self.reinjections = 0

    def inject(self, run_id: str) -> GroundTruth:
        self.run_id = run_id
        self.name = chaos_name(self.scenario.id, run_id)
        body = build_network_body(self.scenario, self.name, self.ctx.namespace, run_id)
        self.ctx.chaos.create(body)
        self.ctx.chaos.wait_injected(KIND, self.name)
        self.last_ground_truth = GroundTruth(
            fault_type=self.scenario.fault_type,
            target=self.scenario.target,
            t_inject=datetime.now(UTC),
            params=body["spec"]["delay"],
            chaos_object=f"{KIND}/{self.name}",
        )
        return self.last_ground_truth

    def reinject(self, pods: list[str] | None = None) -> str | None:
        """ADR-007: re-bind the fault to the current pods (Chaos Mesh selects pods only at creation);
        `pods` restricts it to those pod names (frozen keeper, ADR-023)."""
        if not self.name or not self.run_id:
            return None
        self.ctx.chaos.delete(KIND, self.name)
        self.reinjections += 1
        self.name = chaos_name(f"{self.scenario.id}-r{self.reinjections}", self.run_id)
        body = build_network_body(self.scenario, self.name, self.ctx.namespace, self.run_id, pods)
        self.ctx.chaos.create(body)
        self.ctx.chaos.wait_injected(KIND, self.name)
        return f"{KIND}/{self.name}"

    def is_active(self) -> bool:
        return (
            bool(self.name) and self.ctx.chaos.conditions(KIND, self.name or "").get("AllInjected") == "True"
        )

    def cleanup(self) -> None:
        """Delete every chaos object of the run by its label (all re-injections, also one whose
        creation or `wait_injected` failed half-way), then the current one by name if still there."""
        if self.run_id:
            self.ctx.chaos.delete_run(self.run_id)
        if self.name:
            self.ctx.chaos.delete(KIND, self.name)

    def describe(self) -> dict[str, Any]:
        return {
            "kind": KIND,
            "name": self.name,
            "target": self.scenario.target,
            "params": self.scenario.params,
        }
