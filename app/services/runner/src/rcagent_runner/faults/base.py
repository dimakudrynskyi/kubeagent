"""Common interface of fault injectors."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from rcagent_core.schemas import GroundTruth, Scenario

if TYPE_CHECKING:
    from rcagent_core.telemetry.k8s import K8sReader
    from rcagent_runner.chaos import ChaosClient
    from rcagent_runner.k8s_rw import K8sWriter


@dataclass
class FaultContext:
    """Clients a fault may need; injected so faults are testable with fakes."""

    chaos: ChaosClient
    writer: K8sWriter
    reader: K8sReader
    namespace: str = "boutique"


class Fault(Protocol):
    scenario: Scenario
    last_ground_truth: GroundTruth | None

    def inject(self, run_id: str) -> GroundTruth: ...

    def reinject(self, pods: list[str] | None = None) -> str | None:
        """Re-bind the fault; `pods` = only these pod names (frozen keeper, ADR-023), None = by label."""
        ...

    def is_active(self) -> bool: ...

    def cleanup(self) -> None: ...

    def describe(self) -> dict[str, Any]: ...
