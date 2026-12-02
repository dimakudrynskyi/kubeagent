"""Synthetic cluster snapshot + overview for UI development (ADR-028). Deterministic (seed 42).

Shapes follow apps/cluster/snapshot.py and apps/cluster/views.build_overview exactly; numbers sit in the
ranges measured on the stand (soak 03.10.2026: nodes ~5 % CPU, 3.3 / 1.0 GiB) but are NOT measurements.
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

NOTE = "synthetic data for UI development; not a measurement"
T0 = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)
GI, MI = 2**30, 2**20
SERVICES = [
    "frontend",
    "checkoutservice",
    "productcatalogservice",
    "currencyservice",
    "paymentservice",
    "emailservice",
    "recommendationservice",
    "cartservice",
    "shippingservice",
    "adservice",
    "redis-cart",
    "loadgenerator",
]
TRACED = {
    "frontend",
    "checkoutservice",
    "productcatalogservice",
    "currencyservice",
    "paymentservice",
    "emailservice",
    "recommendationservice",
}
LIMITS = {
    "frontend": (300, 256),
    "cartservice": (300, 128),
    "checkoutservice": (200, 128),
    "adservice": (300, 300),
    "redis-cart": (125, 256),
    "loadgenerator": (500, 512),
    "frontend-proxy": (200, 128),
}
EDGES = [
    ("frontend", "cartservice", 1200),
    ("frontend", "productcatalogservice", 3100),
    ("frontend", "currencyservice", 2900),
    ("frontend", "recommendationservice", 900),
    ("frontend", "checkoutservice", 160),
    ("frontend", "adservice", 800),
    ("frontend", "shippingservice", 300),
    ("checkoutservice", "cartservice", 160),
    ("checkoutservice", "productcatalogservice", 320),
    ("checkoutservice", "currencyservice", 480),
    ("checkoutservice", "paymentservice", 160),
    ("checkoutservice", "emailservice", 160),
    ("checkoutservice", "shippingservice", 160),
    ("recommendationservice", "productcatalogservice", 900),
    ("cartservice", "redis-cart", 1360),
    ("frontend-proxy", "frontend", 5400),
    ("loadgenerator", "frontend-proxy", 5400),
]
ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"
CONDITIONS_OK = {"Ready": "True", "MemoryPressure": "False", "DiskPressure": "False", "PIDPressure": "False"}


def res(cpu_m: int, mem_mi: int) -> dict[str, int]:
    return {"cpu_m": cpu_m, "mem_b": mem_mi * MI}


def pod(
    rng: random.Random,
    name: str,
    suffix: str,
    *,
    age_h: float,
    restarts: int = 0,
    waiting: str | None = None,
    oom: bool = False,
    cpu_share: float | None = None,
) -> dict[str, Any]:
    lim_cpu, lim_mem = LIMITS.get(name, (200, 128))
    cpu = int(lim_cpu * (cpu_share if cpu_share is not None else rng.uniform(0.03, 0.25)))
    mem = int(lim_mem * MI * rng.uniform(0.25, 0.6))
    last = (
        {"reason": "OOMKilled", "exit_code": 137, "t": (T0 - timedelta(minutes=9)).isoformat()}
        if oom
        else None
    )
    state = {
        "name": "server",
        "state": "waiting" if waiting else "running",
        "reason": waiting,
        "last_termination": last,
    }
    return {
        "namespace": "boutique",
        "name": f"{name}-{suffix}",
        "owner": {"kind": "ReplicaSet", "name": f"{name}-{suffix[:10]}"},
        "node": "kpi-k3s-worker",
        "phase": "Pending" if waiting else "Running",
        "ready": "0/1" if waiting else "1/1",
        "restarts": restarts,
        "age_s": int(age_h * 3600),
        "requests": res(lim_cpu // 2, lim_mem // 2),
        "limits": res(lim_cpu, lim_mem),
        "usage": None if waiting else {"cpu_m": cpu, "mem_b": mem},
        "containers": [state],
    }


def build(rng: random.Random) -> tuple[dict[str, Any], dict[str, Any]]:
    def sfx() -> str:
        return "".join(rng.choices(ALPHABET, k=10)) + "-" + "".join(rng.choices(ALPHABET, k=5))

    pods: list[dict[str, Any]] = []
    pod_of: dict[str, dict[str, Any]] = {}  # first (running) pod per service: source of overview cpu/mem
    workloads: list[dict[str, Any]] = []
    for name in [*SERVICES, "frontend-proxy"]:
        age = rng.uniform(20, 70)
        if name == "cartservice":
            pods.append(pod(rng, name, sfx(), age_h=age, cpu_share=0.96))
        elif name == "checkoutservice":
            pods.append(pod(rng, name, sfx(), age_h=age, restarts=4, oom=True))
        elif name == "recommendationservice":
            pods.append(pod(rng, name, sfx(), age_h=age))
            pods.append(pod(rng, name, sfx(), age_h=0.02, waiting="ContainerCreating"))
        else:
            pods.append(pod(rng, name, sfx(), age_h=age))
        pod_of[name] = pods[-2] if name == "recommendationservice" else pods[-1]
        desired = 2 if name == "recommendationservice" else 1
        workloads.append(
            {
                "namespace": "boutique",
                "name": name,
                "kind": "Deployment",
                "desired": desired,
                "ready": 1,
                "available": 1,
                "updated": 1,
                "image": f"ghcr.io/example/{name}:v0.10.7",
                "revision": "3" if name == "recommendationservice" else "1",
                "conditions": [{"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable"}],
                "age_s": int(age * 3600),
            }
        )
    reasons = [
        ("Warning", "BackOff", "Pod", "checkoutservice", "Back-off restarting failed container server"),
        ("Warning", "Unhealthy", "Pod", "cartservice", "Liveness probe failed: timeout"),
        ("Normal", "ScalingReplicaSet", "Deployment", "recommendationservice", "Scaled up replica set to 2"),
        ("Normal", "Pulled", "Pod", "recommendationservice", "Container image already present on machine"),
        ("Normal", "Created", "Pod", "recommendationservice", "Created container server"),
        (
            "Warning",
            "OOMKilling",
            "Node",
            "kpi-k3s-worker",
            "Memory cgroup out of memory: Killed process (server)",
        ),
    ]
    events: list[dict[str, Any]] = []
    for i in range(12):
        typ, reason, kind, name, msg = reasons[i % len(reasons)]
        events.append(
            {
                "t": (T0 - timedelta(minutes=2 + 4 * i)).isoformat(),
                "type": typ,
                "reason": reason,
                "kind": kind,
                "name": name
                if kind != "Pod"
                else next(p["name"] for p in pods if p["name"].startswith(name)),
                "namespace": "boutique" if kind != "Node" else "",
                "message": msg,
                "count": 1 + i % 4,
            }
        )
    nodes: list[dict[str, Any]] = [
        {
            "name": "kpi-k3s-server",
            "role": "control",
            "ready": True,
            "kubelet": "v1.37.1",
            "conditions": dict(CONDITIONS_OK),
            "capacity": res(2000, 8 * 1024),
            "allocatable": res(1900, 7 * 1024 + 512),
            "usage": {"cpu_m": 110, "mem_b": int(3.3 * GI)},
        },
        {
            "name": "kpi-k3s-worker",
            "role": "workload",
            "ready": True,
            "kubelet": "v1.37.1",
            "conditions": dict(CONDITIONS_OK),
            "capacity": res(2000, 8 * 1024),
            "allocatable": res(1900, 7 * 1024 + 512),
            "usage": {
                "cpu_m": sum(p["usage"]["cpu_m"] for p in pods if p["usage"]) + 60,
                "mem_b": int(1.0 * GI),
            },
        },
    ]
    chaos = [
        {
            "kind": "StressChaos",
            "name": "rc-cpu-cartservice-01",
            "namespace": "boutique",
            "target": "cartservice",
            "phase": "Running",
            "started": (T0 - timedelta(minutes=6)).isoformat(),
            "duration": "10m",
        }
    ]
    snapshot: dict[str, Any] = {
        "t": T0.isoformat(),
        "source": "fixture",
        "note": NOTE,
        "namespaces": ["boutique", "chaos-mesh", "kube-system", "monitoring"],
        "nodes": nodes,
        "pods": pods,
        "workloads": workloads,
        "events": events,
        "chaos": chaos,
        "metrics_status": {
            "available": True,
            "source": "metrics.k8s.io",
            "sampled_at": T0.isoformat(),
            "pods_with_usage": sum(1 for p in pods if p["usage"]),
            "nodes_with_usage": 2,
        },
        "errors": [],
    }
    services: list[dict[str, Any]] = []
    for name in SERVICES:
        base = rng.uniform(8, 40)
        degraded = name == "cartservice"
        usage, limits = pod_of[name]["usage"], pod_of[name]["limits"]
        services.append(
            {
                "service": name,
                "traced": name in TRACED,
                "cpu_ratio": round(usage["cpu_m"] / limits["cpu_m"], 3),
                "mem_bytes": usage["mem_b"],
                "p50_ms": round(base * 0.6, 1),
                "p99_ms": round(base * (6 if degraded else 1.05), 1),
                "p99_ref_ms": round(base, 1),
                "error_rate": 0.0,
                "degraded": degraded,
            }
        )
    overview: dict[str, Any] = {
        "t": T0.isoformat(),
        "source": "fixture",
        "note": NOTE,
        "nodes": [
            {
                "name": n["name"],
                "role": n["role"],
                "ready": True,
                "cpu_capacity": "2",
                "memory_capacity": "8Gi",
                "kubelet": "v1.37.1",
            }
            for n in nodes
        ],
        "frontend": {"p99_ms": 212.4, "error_rate": 0.0, "rps": 5.5},
        "services": services,
        "graph": {
            "nodes": sorted({a for a, _, _ in EDGES} | {b for _, b, _ in EDGES}),
            "edges": [{"parent": a, "child": b, "calls": c} for a, b, c in EDGES],
        },
    }
    return snapshot, overview


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "fixtures"))
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    snapshot, overview = build(random.Random(a.seed))  # noqa: S311 - seeded fixture data, not security
    (out / "cluster_snapshot.json").write_text(json.dumps(snapshot, indent=2) + "\n")
    (out / "cluster_overview.json").write_text(json.dumps(overview, indent=2) + "\n")


if __name__ == "__main__":
    main()
