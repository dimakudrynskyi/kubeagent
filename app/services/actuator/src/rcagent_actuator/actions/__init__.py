"""The fixed action vocabulary (passport): restart_pod, rollback_deployment, scale_up, traffic_limit."""

from __future__ import annotations

from rcagent_actuator.actions.base import (
    Action,
    ActionError,
    ActionFactory,
    ActionInterruptedError,
    StopCheck,
)
from rcagent_actuator.actions.restart import RestartPod
from rcagent_actuator.actions.rollback import RollbackDeployment
from rcagent_actuator.actions.scale import ScaleUp
from rcagent_actuator.actions.traffic import TrafficLimit
from rcagent_actuator.k8s import Writer
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import ActionName

# Registry: action name -> factory binding the writer and the policy parameters.
ACTIONS: dict[ActionName, ActionFactory] = {
    "restart_pod": RestartPod,
    "rollback_deployment": RollbackDeployment,
    "scale_up": ScaleUp,
    "traffic_limit": TrafficLimit,
}


def build_actions(writer: Writer, policy: PolicyConfig) -> dict[ActionName, Action]:
    return {name: factory(writer, policy) for name, factory in ACTIONS.items()}


__all__ = [
    "ACTIONS",
    "Action",
    "ActionError",
    "ActionFactory",
    "ActionInterruptedError",
    "StopCheck",
    "build_actions",
]
