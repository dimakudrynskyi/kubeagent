"""CPU and memory stress via Chaos Mesh StressChaos."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from rcagent_core.schemas import GroundTruth, Scenario
from rcagent_runner.chaos import RUN_ANNOTATION, RUN_LABEL, run_label
from rcagent_runner.faults.base import FaultContext

KIND = "StressChaos"


def chaos_name(scenario_id: str, run_id: str) -> str:
    # DNS-1123: lowercase, '-' only, ≤ 63 chars
    return f"rc-{scenario_id}-{run_id}".lower().replace("_", "-")[:63].rstrip("-")


def pod_selector(target: str, namespace: str, pods: list[str] | None = None) -> dict[str, Any]:
    """Chaos Mesh selector: the target's pods by label, or exactly the named pods.

    Named pods are used by the keeper once remediation began (ADR-023: the fault is bound to the pod
    instances that existed then); with `pods` Chaos Mesh selects exactly those pods by name.
    """
    if pods:
        return {"pods": {namespace: sorted(pods)}}
    return {"namespaces": [namespace], "labelSelectors": {"app": target}}


def build_stress_body(
    scenario: Scenario,
    name: str,
    namespace: str,
    run_id: str,
    memory_size: str | None = None,
    *,
    pods: list[str] | None = None,
) -> dict[str, Any]:
    """Pure builder of the StressChaos object (unit-tested without a cluster)."""
    p = scenario.params
    stressors: dict[str, Any] = {}
    if "cpu" in p.get("stressors", {}):
        cpu = p["stressors"]["cpu"]
        stressors["cpu"] = {"workers": int(cpu.get("workers", 1)), "load": int(cpu.get("load", 100))}
    if "memory" in p.get("stressors", {}):
        mem = p["stressors"]["memory"]
        if memory_size is None:
            raise ValueError("memory_size must be computed from the container limit")
        stressors["memory"] = {"workers": int(mem.get("workers", 1)), "size": memory_size}
        if "oomScoreAdj" in mem:
            stressors["memory"]["oomScoreAdj"] = int(mem["oomScoreAdj"])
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
            "mode": p.get("mode", "one"),
            "selector": pod_selector(scenario.target, namespace, pods),
            "stressors": stressors,
        },
    }
    if "duration" in p:
        body["spec"]["duration"] = p["duration"]
    return body


class _StressFault:
    def __init__(self, scenario: Scenario, ctx: FaultContext) -> None:
        self.scenario = scenario
        self.ctx = ctx
        self.name: str | None = None
        self.last_ground_truth: GroundTruth | None = None
        self.run_id: str | None = None
        self.reinjections = 0

    def _memory_size(self) -> str | None:
        mem = self.scenario.params.get("stressors", {}).get("memory")
        if not mem:
            return None
        if "size" in mem:
            return str(mem["size"])
        fraction = float(mem.get("size_fraction_of_limit", 0.8))
        limit_bytes = self.ctx.reader.deployment(self.scenario.target).limits.get("memory")
        if not limit_bytes:
            raise ValueError(f"{self.scenario.target}: no memory limit to derive the stress size from")
        return f"{int(limit_bytes * fraction) // (1024 * 1024)}MB"

    def inject(self, run_id: str) -> GroundTruth:
        self.run_id = run_id
        self.name = chaos_name(self.scenario.id, run_id)
        body = build_stress_body(self.scenario, self.name, self.ctx.namespace, run_id, self._memory_size())
        self.ctx.chaos.create(body)
        self.ctx.chaos.wait_injected(KIND, self.name)
        self.last_ground_truth = GroundTruth(
            fault_type=self.scenario.fault_type,
            target=self.scenario.target,
            t_inject=datetime.now(UTC),
            params=body["spec"]["stressors"],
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
        body = build_stress_body(
            self.scenario, self.name, self.ctx.namespace, self.run_id, self._memory_size(), pods=pods
        )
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


class CpuStressFault(_StressFault):
    pass


class MemStressFault(_StressFault):
    pass
