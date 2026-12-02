"""Fault injectors: one class per fault type, all implementing the `Fault` protocol."""

from __future__ import annotations

from typing import Any

from rcagent_core.schemas import Scenario
from rcagent_runner.faults.base import Fault, FaultContext
from rcagent_runner.faults.deploy import BadDeployFault
from rcagent_runner.faults.network import NetDelayFault
from rcagent_runner.faults.stress import CpuStressFault, MemStressFault

_REGISTRY: dict[str, type[Any]] = {
    "cpu_stress": CpuStressFault,
    "mem_stress": MemStressFault,
    "net_delay": NetDelayFault,
    "bad_deploy": BadDeployFault,
}


def build_fault(scenario: Scenario, ctx: FaultContext) -> Fault:
    """Factory: scenario.fault_type → injector instance."""
    fault: Fault = _REGISTRY[scenario.fault_type](scenario, ctx)
    return fault


__all__ = [
    "BadDeployFault",
    "CpuStressFault",
    "Fault",
    "FaultContext",
    "MemStressFault",
    "NetDelayFault",
    "build_fault",
]
