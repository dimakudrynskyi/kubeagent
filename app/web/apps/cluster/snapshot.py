"""Read-only cluster snapshot for the UI (spec §3.1): nodes, pods, workloads, events, chaos objects,
namespaces, metrics.k8s.io usage. Each collector is isolated: a failure fills `errors` and leaves its
list empty; the endpoint never fails because one source is down. Base units: millicores, bytes, seconds.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from kubernetes import client as k8s_client
from kubernetes import config as k8s_config

METRICS = ("metrics.k8s.io", "v1beta1")
CHAOS = ("chaos-mesh.org", "v1alpha1")
CHAOS_PLURALS = ("stresschaos", "networkchaos", "podchaos")
TIMEOUT = (3, 5)  # (connect, read) seconds per API call: an unreachable API server must not hang the worker
_SUFFIX = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "k": 10**3, "M": 10**6, "G": 10**9}


def cpu_m(q: str | None) -> int:
    """Kubernetes CPU quantity → millicores ("2" → 2000, "1900m" → 1900, "123456n" → 0)."""
    if not q:
        return 0
    if q.endswith("n"):
        return int(int(q[:-1]) / 1_000_000)
    if q.endswith("u"):
        return int(int(q[:-1]) / 1_000)
    if q.endswith("m"):
        return int(q[:-1])
    return int(float(q) * 1000)


def mem_b(q: str | None) -> int:
    """Kubernetes memory quantity → bytes ("8Gi", "64Mi", "1000")."""
    if not q:
        return 0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([A-Za-z]*)", q)
    if not m:
        return 0
    return int(float(m.group(1)) * _SUFFIX.get(m.group(2), 1))


def _res(d: dict[str, str] | None) -> dict[str, int] | None:
    if not d:
        return None
    return {"cpu_m": cpu_m(d.get("cpu")), "mem_b": mem_b(d.get("memory"))}


def _sum(parts: list[dict[str, int] | None]) -> dict[str, int] | None:
    known = [p for p in parts if p]
    if not known:
        return None
    return {"cpu_m": sum(p["cpu_m"] for p in known), "mem_b": sum(p["mem_b"] for p in known)}


def _age(ts: datetime | None, now: datetime) -> int | None:
    return None if ts is None else int((now - ts).total_seconds())


def _clients() -> tuple[Any, Any, Any, Any]:
    cfg = k8s_config.new_client_from_config(config_file=settings.KUBECONFIG_VIEWER)
    return (
        k8s_client.CoreV1Api(cfg),
        k8s_client.AppsV1Api(cfg),
        k8s_client.CustomObjectsApi(cfg),
        k8s_client.CustomObjectsApi(cfg),
    )


def _node_usage(metrics: Any) -> dict[str, dict[str, int]]:
    items = metrics.list_cluster_custom_object(*METRICS, "nodes", _request_timeout=TIMEOUT).get("items", [])
    return {
        i["metadata"]["name"]: {"cpu_m": cpu_m(i["usage"]["cpu"]), "mem_b": mem_b(i["usage"]["memory"])}
        for i in items
    }


def _pod_usage(metrics: Any) -> dict[tuple[str, str], dict[str, int]]:
    items = metrics.list_cluster_custom_object(*METRICS, "pods", _request_timeout=TIMEOUT).get("items", [])
    out: dict[tuple[str, str], dict[str, int]] = {}
    for i in items:
        key = (i["metadata"]["namespace"], i["metadata"]["name"])
        out[key] = {
            "cpu_m": sum(cpu_m(c["usage"]["cpu"]) for c in i["containers"]),
            "mem_b": sum(mem_b(c["usage"]["memory"]) for c in i["containers"]),
        }
    return out


def _usage_or_error(
    fn: Callable[[Any], dict[Any, dict[str, int]]], metrics: Any, errors: list[dict[str, str]] | None
) -> dict[Any, dict[str, int]]:
    """Usage map, or {} with the failure recorded: metrics are optional, but never silently missing."""
    try:
        return fn(metrics)
    except Exception as exc:
        entry = {"source": "metrics", "error": f"{type(exc).__name__}: {exc}"}
        if errors is not None and entry not in errors:
            errors.append(entry)
        return {}


def collect_namespaces(core: Any) -> list[str]:
    return sorted(n.metadata.name for n in core.list_namespace(_request_timeout=TIMEOUT).items)


def collect_nodes(
    core: Any, metrics: Any, errors: list[dict[str, str]] | None = None
) -> list[dict[str, Any]]:
    usage = _usage_or_error(_node_usage, metrics, errors)
    rows = []
    for n in core.list_node(_request_timeout=TIMEOUT).items:
        conds = {c.type: c.status for c in n.status.conditions or []}
        rows.append(
            {
                "name": n.metadata.name,
                "role": (n.metadata.labels or {}).get("role", ""),
                "ready": conds.get("Ready") == "True",
                "kubelet": n.status.node_info.kubelet_version,
                "conditions": conds,
                "capacity": _res(n.status.capacity),
                "allocatable": _res(n.status.allocatable),
                "usage": usage.get(n.metadata.name),
            }
        )
    return rows


def _container(cs: Any) -> dict[str, Any]:
    st = cs.state
    if st is not None and st.waiting is not None:
        state, reason = "waiting", st.waiting.reason
    elif st is not None and st.terminated is not None:
        state, reason = "terminated", st.terminated.reason
    else:
        state, reason = "running", None
    last = None
    lt = getattr(cs.last_state, "terminated", None) if cs.last_state is not None else None
    if lt is not None:
        last = {
            "reason": lt.reason,
            "exit_code": lt.exit_code,
            "t": lt.finished_at.isoformat() if lt.finished_at else None,
        }
    return {"name": cs.name, "state": state, "reason": reason, "last_termination": last}


def collect_pods(
    core: Any, metrics: Any, now: datetime, errors: list[dict[str, str]] | None = None
) -> list[dict[str, Any]]:
    usage = _usage_or_error(_pod_usage, metrics, errors)
    rows = []
    for p in core.list_pod_for_all_namespaces(_request_timeout=TIMEOUT).items:
        statuses = p.status.container_statuses or []
        owners = p.metadata.owner_references or []
        rows.append(
            {
                "namespace": p.metadata.namespace,
                "name": p.metadata.name,
                "owner": {"kind": owners[0].kind, "name": owners[0].name} if owners else None,
                "node": p.spec.node_name,
                "phase": p.status.phase,
                "ready": f"{sum(1 for c in statuses if c.ready)}/{len(p.spec.containers)}",
                "restarts": sum(c.restart_count for c in statuses),
                "age_s": _age(p.metadata.creation_timestamp, now),
                "requests": _sum([_res(c.resources.requests) for c in p.spec.containers]),
                "limits": _sum([_res(c.resources.limits) for c in p.spec.containers]),
                "usage": usage.get((p.metadata.namespace, p.metadata.name)),
                "containers": [_container(c) for c in statuses],
            }
        )
    return rows


def collect_workloads(apps: Any, now: datetime) -> list[dict[str, Any]]:
    rows = []
    for d in apps.list_deployment_for_all_namespaces(_request_timeout=TIMEOUT).items:
        st = d.status
        rows.append(
            {
                "namespace": d.metadata.namespace,
                "name": d.metadata.name,
                "kind": "Deployment",
                "desired": d.spec.replicas or 0,
                "ready": st.ready_replicas or 0,
                "available": st.available_replicas or 0,
                "updated": st.updated_replicas or 0,
                "image": d.spec.template.spec.containers[0].image if d.spec.template.spec.containers else "",
                "revision": (d.metadata.annotations or {}).get("deployment.kubernetes.io/revision", ""),
                "conditions": [
                    {"type": c.type, "status": c.status, "reason": c.reason} for c in st.conditions or []
                ],
                "age_s": _age(d.metadata.creation_timestamp, now),
            }
        )
    return rows


def collect_events(core: Any, now: datetime) -> list[dict[str, Any]]:
    since = now - timedelta(hours=1)
    rows = []
    for e in core.list_event_for_all_namespaces(_request_timeout=TIMEOUT).items:
        t = e.last_timestamp or getattr(e, "event_time", None)
        if t is None or t < since:
            continue
        rows.append(
            {
                "t": t.isoformat(),
                "type": e.type,
                "reason": e.reason,
                "kind": e.involved_object.kind,
                "name": e.involved_object.name,
                "namespace": e.involved_object.namespace,
                "message": e.message,
                "count": e.count or 1,
            }
        )
    rows.sort(key=lambda r: r["t"], reverse=True)
    return rows[:200]


def _chaos_phase(o: dict[str, Any]) -> str:
    status = o.get("status", {})
    cond = {c["type"]: c["status"] for c in status.get("conditions", [])}
    injected, recovered = cond.get("AllInjected") == "True", cond.get("AllRecovered") == "True"
    if (injected and recovered) or status.get("experiment", {}).get("desiredPhase") == "Stop":
        return "Finished"
    return "Running" if injected else "Pending"


def collect_chaos(custom: Any) -> list[dict[str, Any]]:
    """Chaos objects of the stand namespace. A plural that fails (CRD absent, 404) is skipped; only when
    every plural fails does the error propagate, so the snapshot records it under `chaos`."""
    rows: list[dict[str, Any]] = []
    failures: list[Exception] = []
    for plural in CHAOS_PLURALS:
        try:
            items = custom.list_namespaced_custom_object(
                *CHAOS, "boutique", plural, _request_timeout=TIMEOUT
            ).get("items", [])
        except Exception as exc:
            failures.append(exc)
            continue
        for o in items:
            sel = o.get("spec", {}).get("selector", {}).get("labelSelectors", {})
            rows.append(
                {
                    "kind": o["kind"],
                    "name": o["metadata"]["name"],
                    "namespace": o["metadata"]["namespace"],
                    "target": sel.get("app", ""),
                    "phase": _chaos_phase(o),
                    "started": o["metadata"].get("creationTimestamp"),
                    "duration": o.get("spec", {}).get("duration"),
                }
            )
    if failures and len(failures) == len(CHAOS_PLURALS):
        raise failures[-1]
    return rows


def _shift(ts: Any, delta: timedelta) -> Any:
    return (datetime.fromisoformat(ts) + delta).isoformat() if isinstance(ts, str) else ts


def _rebase(data: dict[str, Any], delta: timedelta) -> None:
    """Shift the absolute timestamps of a fixture by `delta`; keys that are absent or null are left alone.
    `age_s` values are relative and stay as they are."""
    for event in data.get("events") or []:
        if "t" in event:
            event["t"] = _shift(event["t"], delta)
    for item in data.get("chaos") or []:
        if "started" in item:
            item["started"] = _shift(item["started"], delta)
    for pod in data.get("pods") or []:
        for container in pod.get("containers") or []:
            last = container.get("last_termination")
            if last and "t" in last:
                last["t"] = _shift(last["t"], delta)
    status = data.get("metrics_status")
    if status and "sampled_at" in status:
        status["sampled_at"] = _shift(status["sampled_at"], delta)


def load_fixture(name: str) -> dict[str, Any]:
    """Fixture file with its timeline moved so that the fixture's own `t` becomes now."""
    path = Path(settings.CLUSTER_FIXTURES_DIR) / name
    data: dict[str, Any] = json.loads(path.read_text())
    now = datetime.now(UTC).replace(microsecond=0)
    _rebase(data, now - datetime.fromisoformat(data["t"]))
    data["t"] = now.isoformat()
    data["source"] = "fixture"
    return data


def build_snapshot() -> dict[str, Any]:
    if settings.CLUSTER_SOURCE == "fixture":
        return load_fixture("cluster_snapshot.json")
    now = datetime.now(UTC).replace(microsecond=0)
    out: dict[str, Any] = {
        "t": now.isoformat(),
        "source": "live",
        "namespaces": [],
        "nodes": [],
        "pods": [],
        "workloads": [],
        "events": [],
        "chaos": [],
        "metrics_status": {
            "available": False,
            "source": "metrics.k8s.io",
            "sampled_at": None,
            "pods_with_usage": 0,
            "nodes_with_usage": 0,
        },
        "errors": [],
    }
    try:
        core, apps, metrics, custom = _clients()
    except Exception as exc:
        out["errors"] = [
            {"source": s, "error": f"{type(exc).__name__}: {exc}"}
            for s in ("namespaces", "nodes", "pods", "workloads", "events", "chaos", "metrics")
        ]
        return out
    metrics_errors: list[dict[str, str]] = []
    jobs: list[tuple[str, Any]] = [
        ("namespaces", lambda: collect_namespaces(core)),
        ("nodes", lambda: collect_nodes(core, metrics, metrics_errors)),
        ("pods", lambda: collect_pods(core, metrics, now, metrics_errors)),
        ("workloads", lambda: collect_workloads(apps, now)),
        ("events", lambda: collect_events(core, now)),
        ("chaos", lambda: collect_chaos(custom)),
    ]
    for key, fn in jobs:
        try:
            out[key] = fn()
        except Exception as exc:
            out["errors"].append({"source": key, "error": f"{type(exc).__name__}: {exc}"})
    out["errors"].extend(metrics_errors)
    nodes_u = sum(1 for n in out["nodes"] if n.get("usage"))
    pods_u = sum(1 for p in out["pods"] if p.get("usage"))
    if nodes_u or pods_u:
        out["metrics_status"] = {
            "available": True,
            "source": "metrics.k8s.io",
            "sampled_at": now.isoformat(),
            "pods_with_usage": pods_u,
            "nodes_with_usage": nodes_u,
        }
    elif not metrics_errors and (out["nodes"] or out["pods"]):
        out["errors"].append({"source": "metrics", "error": "metrics.k8s.io returned no usage"})
    return out
