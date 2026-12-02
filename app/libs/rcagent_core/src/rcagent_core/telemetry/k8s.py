"""Read-only Kubernetes view of the stand (ServiceAccount brain-ro / viewer).

Only get/list on pods, deployments, replicasets, events and pods/log. No write method
exists in this module by design (ARCHITECTURE.md §3, §9).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from kubernetes import client, config

# Per-call timeout (s) of every Kubernetes API request (connect + read): a hung API server must never
# stall an incident or the matrix; the client's own retries (5) still cover transient disconnects.
K8S_REQUEST_TIMEOUT_S = 30


@dataclass
class PodState:
    name: str
    phase: str
    ready: bool
    restarts: int
    last_termination_reason: str | None
    image: str | None
    node: str | None
    started_at: datetime | None


@dataclass
class DeploymentState:
    name: str
    replicas: int
    ready_replicas: int
    revision: int | None
    image: str | None
    env: dict[str, str] = field(default_factory=dict)
    limits: dict[str, float] = field(default_factory=dict)  # cpu (cores), memory (bytes)
    last_update: datetime | None = None


class K8sReader:
    def __init__(self, kubeconfig: Path | str, namespace: str = "boutique") -> None:
        api_client = config.new_client_from_config(config_file=str(kubeconfig))
        api_client.configuration.retries = 5  # transient disconnects (operator ISP) must not fail a step
        self.core = client.CoreV1Api(api_client)
        self.apps = client.AppsV1Api(api_client)
        self.namespace = namespace

    # ------------------------------------------------------------------ pods

    def pods(self, service: str) -> list[PodState]:
        pods = self.core.list_namespaced_pod(
            self.namespace, label_selector=f"app={service}", _request_timeout=K8S_REQUEST_TIMEOUT_S
        ).items
        return [_pod_state(p) for p in pods]

    def pod_names(self, service: str) -> set[str]:
        pods = self.core.list_namespaced_pod(
            self.namespace, label_selector=f"app={service}", _request_timeout=K8S_REQUEST_TIMEOUT_S
        ).items
        return {p.metadata.name for p in pods if p.metadata.deletion_timestamp is None}

    def pod_signatures(self, service: str) -> set[str]:
        """`<pod>#<restarts>`: changes when a pod is recreated *or* its container restarts in place
        (an OOM-killed container restarts inside the same pod and loses the injected stress)."""
        pods = self.core.list_namespaced_pod(
            self.namespace, label_selector=f"app={service}", _request_timeout=K8S_REQUEST_TIMEOUT_S
        ).items
        out: set[str] = set()
        for p in pods:
            if p.metadata.deletion_timestamp is not None:
                continue
            restarts = sum(s.restart_count for s in (p.status.container_statuses or []))
            out.add(f"{p.metadata.name}#{restarts}")
        return out

    def logs(self, service: str, tail_lines: int = 200, container: str | None = None) -> dict[str, str]:
        """Tail of logs per pod of the service (bytes-bounded by tail_lines)."""
        out: dict[str, str] = {}
        for p in self.core.list_namespaced_pod(
            self.namespace, label_selector=f"app={service}", _request_timeout=K8S_REQUEST_TIMEOUT_S
        ).items:
            kwargs: dict[str, Any] = {"tail_lines": tail_lines}
            if container:
                kwargs["container"] = container
            try:
                # Raw bytes: with content preloading the client returns `str(bytes)` ("b'...\\n...'",
                # observed 06.10.2026), i.e. one line with literal "\n" escapes.
                resp = self.core.read_namespaced_pod_log(
                    p.metadata.name,
                    self.namespace,
                    _preload_content=False,
                    **kwargs,
                    _request_timeout=K8S_REQUEST_TIMEOUT_S,
                )
                out[p.metadata.name] = resp.data.decode("utf-8", errors="replace")
            except client.ApiException as exc:  # pod may be terminating
                out[p.metadata.name] = f"<log unavailable: {exc.status}>"
        return out

    # ------------------------------------------------------------------ deployments

    def deployment(self, service: str) -> DeploymentState:
        d = self.apps.read_namespaced_deployment(
            service, self.namespace, _request_timeout=K8S_REQUEST_TIMEOUT_S
        )
        container = d.spec.template.spec.containers[0]
        env = {e.name: (e.value or "") for e in (container.env or []) if e.value is not None}
        ann = d.metadata.annotations or {}
        rev = ann.get("deployment.kubernetes.io/revision")
        last_update = None
        for cond in d.status.conditions or []:
            if cond.type == "Progressing" and cond.last_update_time:
                last_update = cond.last_update_time
        limits: dict[str, float] = {}
        raw_limits = (container.resources.limits or {}) if container.resources else {}
        if "cpu" in raw_limits:
            limits["cpu"] = parse_cpu(raw_limits["cpu"])
        if "memory" in raw_limits:
            limits["memory"] = parse_memory(raw_limits["memory"])
        return DeploymentState(
            name=service,
            replicas=d.spec.replicas or 0,
            ready_replicas=d.status.ready_replicas or 0,
            revision=int(rev) if rev else None,
            image=container.image,
            env=env,
            limits=limits,
            last_update=last_update,
        )

    def events(self, service: str, limit: int = 20) -> list[dict[str, Any]]:
        evs = self.core.list_namespaced_event(
            self.namespace, field_selector="type=Warning", _request_timeout=K8S_REQUEST_TIMEOUT_S
        ).items
        rows = [
            {
                "time": (e.last_timestamp or e.event_time or e.metadata.creation_timestamp),
                "object": e.involved_object.name,
                "reason": e.reason,
                "message": e.message,
            }
            for e in evs
            if e.involved_object.name and e.involved_object.name.startswith(service)
        ]
        rows.sort(key=lambda r: r["time"] or datetime.min, reverse=True)
        return rows[:limit]


def _pod_state(p: Any) -> PodState:
    statuses = p.status.container_statuses or []
    ready = bool(statuses) and all(s.ready for s in statuses)
    restarts = sum(s.restart_count for s in statuses)
    reason = None
    for s in statuses:
        term = s.last_state.terminated if s.last_state else None
        if term and term.reason:
            reason = term.reason
    return PodState(
        name=p.metadata.name,
        phase=p.status.phase or "Unknown",
        ready=ready,
        restarts=restarts,
        last_termination_reason=reason,
        image=statuses[0].image if statuses else None,
        node=p.spec.node_name,
        started_at=p.status.start_time,
    )


_MEM_UNITS = {
    "Ki": 1024,
    "Mi": 1024**2,
    "Gi": 1024**3,
    "Ti": 1024**4,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
    "T": 1e12,
}


def parse_cpu(value: str) -> float:
    """Kubernetes CPU quantity → cores ("300m" → 0.3, "1" → 1.0)."""
    value = str(value)
    return float(value[:-1]) / 1000 if value.endswith("m") else float(value)


def parse_memory(value: str) -> float:
    """Kubernetes memory quantity → bytes ("128Mi" → 134217728)."""
    value = str(value)
    for unit, mult in _MEM_UNITS.items():
        if value.endswith(unit):
            return float(value[: -len(unit)]) * mult
    return float(value)
