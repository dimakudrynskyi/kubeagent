"""Cluster snapshot collectors and endpoint: fake kubernetes objects, no network."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS  # noqa: N814
from typing import Any

import pandas as pd
import pytest
from django.conf import settings
from django.core.cache import cache
from rest_framework.test import APIClient

from apps.cluster import snapshot
from apps.cluster.views import _services_now
from rcagent_core.catalog import SERVICES
from rcagent_core.policy import PolicyConfig

NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)


def node(name: str, ready: str = "True") -> Any:
    return NS(
        metadata=NS(name=name, labels={"role": "control"}),
        status=NS(
            conditions=[NS(type="Ready", status=ready), NS(type="MemoryPressure", status="False")],
            capacity={"cpu": "2", "memory": "8Gi"},
            allocatable={"cpu": "1900m", "memory": "7Gi"},
            node_info=NS(kubelet_version="v1.37.1"),
        ),
    )


def pod(
    name: str,
    *,
    restarts: int = 0,
    waiting: str | None = None,
    terminated: str | None = None,
    limits: dict[str, str] | None = None,
) -> Any:
    state = NS(running=NS(), waiting=None, terminated=None)
    if waiting:
        state = NS(running=None, waiting=NS(reason=waiting), terminated=None)
    last = (
        NS(terminated=NS(reason=terminated, exit_code=137, finished_at=NOW - timedelta(minutes=5)))
        if terminated
        else NS(terminated=None)
    )
    c = NS(name="server", state=state, last_state=last, restart_count=restarts, ready=waiting is None)
    spec_c = NS(name="server", resources=NS(requests={"cpu": "100m", "memory": "64Mi"}, limits=limits))
    return NS(
        metadata=NS(
            name=name,
            namespace="boutique",
            owner_references=[NS(kind="ReplicaSet", name=f"{name}-abc")],
            creation_timestamp=NOW - timedelta(hours=1),
        ),
        spec=NS(node_name="kpi-k3s-worker", containers=[spec_c]),
        status=NS(phase="Running", container_statuses=[c]),
    )


class FakeCore:
    def __init__(self, nodes: list[Any], pods: list[Any]) -> None:
        self._nodes, self._pods = nodes, pods

    def list_node(self, **_kw: Any) -> Any:
        return NS(items=self._nodes)

    def list_pod_for_all_namespaces(self, **_kw: Any) -> Any:
        return NS(items=self._pods)

    def list_namespace(self, **_kw: Any) -> Any:
        return NS(items=[NS(metadata=NS(name="boutique")), NS(metadata=NS(name="kube-system"))])

    def list_event_for_all_namespaces(self, **_kw: Any) -> Any:
        return NS(
            items=[
                NS(
                    type="Warning",
                    reason="BackOff",
                    involved_object=NS(kind="Pod", name="checkoutservice-1", namespace="boutique"),
                    message="Back-off restarting",
                    count=4,
                    last_timestamp=NOW - timedelta(minutes=2),
                )
            ]
        )


class FakeMetrics:
    def __init__(self, usage: dict[str, tuple[str, str]]) -> None:
        self.usage = usage  # name -> (cpu, memory)

    def list_cluster_custom_object(self, group: str, version: str, plural: str, **_kw: Any) -> dict[str, Any]:
        if plural == "nodes":
            return {
                "items": [
                    {"metadata": {"name": n}, "usage": {"cpu": c, "memory": m}}
                    for n, (c, m) in self.usage.items()
                    if n.startswith("kpi")
                ]
            }
        return {
            "items": [
                {
                    "metadata": {"name": n, "namespace": "boutique"},
                    "containers": [{"name": "server", "usage": {"cpu": c, "memory": m}}],
                }
                for n, (c, m) in self.usage.items()
                if not n.startswith("kpi")
            ]
        }


def test_parse_quantities() -> None:
    assert snapshot.cpu_m("2") == 2000 and snapshot.cpu_m("1900m") == 1900 and snapshot.cpu_m("123456n") == 0
    assert (
        snapshot.mem_b("8Gi") == 8 * 2**30
        and snapshot.mem_b("64Mi") == 64 * 2**20
        and snapshot.mem_b("1000") == 1000
    )


def test_collect_nodes_with_usage() -> None:
    core = FakeCore([node("kpi-k3s-server"), node("kpi-k3s-worker", ready="False")], [])
    rows = snapshot.collect_nodes(core, FakeMetrics({"kpi-k3s-server": ("120m", "3300Mi")}))
    assert rows[0]["ready"] is True and rows[1]["ready"] is False
    assert rows[0]["usage"] == {"cpu_m": 120, "mem_b": 3300 * 2**20}
    assert rows[1]["usage"] is None
    assert rows[0]["allocatable"] == {"cpu_m": 1900, "mem_b": 7 * 2**30}


def test_collect_pods_states_and_usage() -> None:
    pods = [
        pod("cartservice-1", limits={"cpu": "300m", "memory": "128Mi"}),
        pod("checkoutservice-1", restarts=4, waiting="CrashLoopBackOff", terminated="OOMKilled"),
    ]
    rows = snapshot.collect_pods(FakeCore([], pods), FakeMetrics({"cartservice-1": ("285m", "90Mi")}), NOW)
    cart, chk = rows
    assert cart["limits"] == {"cpu_m": 300, "mem_b": 128 * 2**20} and cart["usage"] == {
        "cpu_m": 285,
        "mem_b": 90 * 2**20,
    }
    assert (
        cart["owner"] == {"kind": "ReplicaSet", "name": "cartservice-1-abc"}
        and cart["age_s"] == 3600
        and cart["ready"] == "1/1"
    )
    assert chk["limits"] is None and chk["usage"] is None and chk["restarts"] == 4 and chk["ready"] == "0/1"
    assert chk["containers"][0]["state"] == "waiting" and chk["containers"][0]["reason"] == "CrashLoopBackOff"
    assert chk["containers"][0]["last_termination"]["reason"] == "OOMKilled"


def test_build_snapshot_survives_a_failing_collector(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("metrics.k8s.io unavailable")

    monkeypatch.setattr(
        snapshot,
        "_clients",
        lambda: (
            FakeCore([node("kpi-k3s-server")], []),
            NS(list_deployment_for_all_namespaces=lambda **_kw: NS(items=[])),
            FakeMetrics({}),
            NS(list_namespaced_custom_object=boom),
        ),
    )
    monkeypatch.setattr(snapshot, "collect_events", boom)
    out = snapshot.build_snapshot()
    assert out["source"] == "live" and len(out["nodes"]) == 1 and out["events"] == [] and out["chaos"] == []
    assert {e["source"] for e in out["errors"]} == {
        "events",
        "chaos",
        "metrics",
    }  # no usage → metrics error too


def test_build_snapshot_without_kubeconfig_reports_every_source(settings: Any) -> None:
    settings.KUBECONFIG_VIEWER = "/nonexistent/viewer.kubeconfig"
    out = snapshot.build_snapshot()
    assert out["nodes"] == [] and out["pods"] == [] and out["metrics_status"]["available"] is False
    assert {e["source"] for e in out["errors"]} >= {
        "nodes",
        "pods",
        "workloads",
        "events",
        "chaos",
        "namespaces",
    }


@pytest.mark.django_db
def test_snapshot_endpoint_requires_auth_and_is_cached(
    client_logged_in: APIClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache.clear()
    calls = {"n": 0}

    def fake() -> dict[str, Any]:
        calls["n"] += 1
        return {
            "t": NOW.isoformat(),
            "source": "live",
            "nodes": [],
            "pods": [],
            "workloads": [],
            "events": [],
            "chaos": [],
            "namespaces": [],
            "metrics_status": {"available": False},
            "errors": [],
        }

    monkeypatch.setattr("apps.cluster.views.build_snapshot", fake)
    assert APIClient().get("/api/cluster/snapshot").status_code in (401, 403)
    assert client_logged_in.get("/api/cluster/snapshot").status_code == 200
    client_logged_in.get("/api/cluster/snapshot")
    assert calls["n"] == 1


class DeadCore(FakeCore):
    def list_node(self, **_kw: Any) -> Any:
        raise TimeoutError("timed out")


@pytest.mark.django_db
def test_snapshot_endpoint_answers_200_when_the_api_server_is_unreachable(
    client_logged_in: APIClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache.clear()
    monkeypatch.setattr(
        snapshot,
        "_clients",
        lambda: (
            DeadCore([], []),
            NS(list_deployment_for_all_namespaces=lambda **_kw: NS(items=[])),
            FakeMetrics({}),
            NS(list_namespaced_custom_object=lambda *_a, **_k: {"items": []}),
        ),
    )
    r = client_logged_in.get("/api/cluster/snapshot")
    body = r.json()
    assert r.status_code == 200 and body["nodes"] == []
    assert any(e["source"] == "nodes" and "timed out" in e["error"] for e in body["errors"])


def test_every_list_call_carries_a_client_timeout() -> None:
    seen: list[Any] = []

    class Spy(FakeCore):
        def list_node(self, **kw: Any) -> Any:
            seen.append(kw.get("_request_timeout"))
            return super().list_node()

        def list_pod_for_all_namespaces(self, **kw: Any) -> Any:
            seen.append(kw.get("_request_timeout"))
            return super().list_pod_for_all_namespaces()

        def list_namespace(self, **kw: Any) -> Any:
            seen.append(kw.get("_request_timeout"))
            return super().list_namespace()

        def list_event_for_all_namespaces(self, **kw: Any) -> Any:
            seen.append(kw.get("_request_timeout"))
            return super().list_event_for_all_namespaces()

    class SpyMetrics(FakeMetrics):
        def list_cluster_custom_object(
            self, group: str, version: str, plural: str, **kw: Any
        ) -> dict[str, Any]:
            seen.append(kw.get("_request_timeout"))
            return super().list_cluster_custom_object(group, version, plural)

    def deployments(**kw: Any) -> Any:
        seen.append(kw.get("_request_timeout"))
        return NS(items=[])

    def chaos_list(*_a: Any, **kw: Any) -> dict[str, Any]:
        seen.append(kw.get("_request_timeout"))
        return {"items": []}

    core = Spy([node("kpi-k3s-server")], [pod("cartservice-1")])
    snapshot.collect_namespaces(core)
    snapshot.collect_nodes(core, SpyMetrics({}))
    snapshot.collect_pods(core, SpyMetrics({}), NOW)
    snapshot.collect_workloads(NS(list_deployment_for_all_namespaces=deployments), NOW)
    snapshot.collect_events(core, NOW)
    snapshot.collect_chaos(NS(list_namespaced_custom_object=chaos_list))
    assert seen and all(t == snapshot.TIMEOUT for t in seen)
    assert len(seen) == 1 + 2 + 2 + 1 + 1 + 3


class DeniedMetrics(FakeMetrics):
    def list_cluster_custom_object(self, group: str, version: str, plural: str, **_kw: Any) -> dict[str, Any]:
        raise RuntimeError("403 forbidden")


def test_metrics_failure_is_reported_with_its_cause_and_usage_degrades() -> None:
    errors: list[dict[str, str]] = []
    nodes = snapshot.collect_nodes(FakeCore([node("kpi-k3s-server")], []), DeniedMetrics({}), errors)
    pods = snapshot.collect_pods(FakeCore([], [pod("cartservice-1")]), DeniedMetrics({}), NOW, errors)
    assert nodes[0]["usage"] is None and pods[0]["usage"] is None
    assert errors == [{"source": "metrics", "error": "RuntimeError: 403 forbidden"}]  # de-duplicated


def test_build_snapshot_shows_the_real_metrics_error_not_the_generic_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        snapshot,
        "_clients",
        lambda: (
            FakeCore([node("kpi-k3s-server")], [pod("cartservice-1")]),
            NS(list_deployment_for_all_namespaces=lambda **_kw: NS(items=[])),
            DeniedMetrics({}),
            NS(list_namespaced_custom_object=lambda *_a, **_k: {"items": []}),
        ),
    )
    out = snapshot.build_snapshot()
    metrics_errors = [e for e in out["errors"] if e["source"] == "metrics"]
    assert len(out["nodes"]) == 1 and out["nodes"][0]["usage"] is None
    assert len(metrics_errors) == 1 and "403 forbidden" in metrics_errors[0]["error"]
    assert out["metrics_status"]["available"] is False


def chaos_obj(
    kind: str, name: str, *, conditions: list[tuple[str, str]], desired: str | None = None
) -> dict[str, Any]:
    status: dict[str, Any] = {"conditions": [{"type": t, "status": v} for t, v in conditions]}
    if desired:
        status["experiment"] = {"desiredPhase": desired}
    return {
        "kind": kind,
        "metadata": {"name": name, "namespace": "boutique", "creationTimestamp": "2026-10-12T11:00:00Z"},
        "spec": {"selector": {"labelSelectors": {"app": "cartservice"}}, "duration": "60s"},
        "status": status,
    }


def test_collect_chaos_phases() -> None:
    objs = [
        chaos_obj("StressChaos", "pending", conditions=[]),
        chaos_obj("StressChaos", "running", conditions=[("AllInjected", "True"), ("AllRecovered", "False")]),
        chaos_obj("StressChaos", "finished", conditions=[("AllInjected", "True"), ("AllRecovered", "True")]),
        chaos_obj("StressChaos", "stopped", conditions=[("AllInjected", "True")], desired="Stop"),
    ]

    def lister(group: str, version: str, namespace: str, plural: str, **_kw: Any) -> dict[str, Any]:
        return {"items": objs if plural == "stresschaos" else []}

    rows = snapshot.collect_chaos(NS(list_namespaced_custom_object=lister))
    assert {r["name"]: r["phase"] for r in rows} == {
        "pending": "Pending",
        "running": "Running",
        "finished": "Finished",
        "stopped": "Finished",
    }
    assert rows[0]["target"] == "cartservice" and rows[0]["duration"] == "60s"


def test_collect_chaos_skips_a_failing_plural_and_raises_only_when_all_fail() -> None:
    def partial(group: str, version: str, namespace: str, plural: str, **_kw: Any) -> dict[str, Any]:
        if plural == "networkchaos":
            raise RuntimeError("404 Not Found")
        return {"items": [chaos_obj("PodChaos", "p", conditions=[])] if plural == "podchaos" else []}

    assert [r["name"] for r in snapshot.collect_chaos(NS(list_namespaced_custom_object=partial))] == ["p"]

    def dead(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("404 Not Found")

    with pytest.raises(RuntimeError, match="404"):
        snapshot.collect_chaos(NS(list_namespaced_custom_object=dead))


def test_fixture_generator_is_deterministic(tmp_path: Path) -> None:
    script = Path(settings.REPO_APP_DIR) / "web/scripts/make_cluster_fixture.py"
    subprocess.run([sys.executable, str(script), "--out", str(tmp_path)], check=True)
    first = (tmp_path / "cluster_overview.json").read_text(), (tmp_path / "cluster_snapshot.json").read_text()
    subprocess.run([sys.executable, str(script), "--out", str(tmp_path)], check=True)
    second = (
        (tmp_path / "cluster_overview.json").read_text(),
        (tmp_path / "cluster_snapshot.json").read_text(),
    )
    assert first == second  # deterministic
    snap = json.loads(first[1])
    assert snap["source"] == "fixture" and "synthetic" in snap["note"]
    assert len(snap["nodes"]) == 2 and all(n["ready"] for n in snap["nodes"])
    names = {w["name"] for w in snap["workloads"]}
    assert {"frontend", "cartservice", "checkoutservice", "loadgenerator", "frontend-proxy"} <= names
    assert len(names) == 13
    cart = next(p for p in snap["pods"] if p["name"].startswith("cartservice"))
    assert cart["usage"]["cpu_m"] >= 0.95 * cart["limits"]["cpu_m"]
    chk = next(p for p in snap["pods"] if p["name"].startswith("checkoutservice"))
    assert chk["restarts"] == 4 and chk["containers"][0]["last_termination"]["reason"] == "OOMKilled"
    rec = next(w for w in snap["workloads"] if w["name"] == "recommendationservice")
    assert rec["desired"] == 2 and rec["updated"] == 1
    assert (
        len(snap["events"]) == 12 and len(snap["chaos"]) == 1 and snap["chaos"][0]["target"] == "cartservice"
    )


@pytest.mark.django_db
def test_fixture_mode_serves_snapshot_and_overview(client_logged_in: APIClient, settings: Any) -> None:
    settings.CLUSTER_SOURCE = "fixture"
    cache.clear()
    snap = client_logged_in.get("/api/cluster/snapshot").json()
    over = client_logged_in.get("/api/cluster/overview").json()
    assert snap["source"] == "fixture" and over["source"] == "fixture"
    assert len(snap["pods"]) >= 14 and len(over["services"]) == 12 and over["graph"]["edges"]


def test_load_fixture_rebases_timestamps_to_now(tmp_path: Path, settings: Any) -> None:
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    ten_min_before = (t0 - timedelta(minutes=10)).isoformat()
    snap = {
        "t": t0.isoformat(),
        "events": [{"t": ten_min_before, "reason": "BackOff"}],
        "chaos": [{"name": "c", "started": ten_min_before}],
        "pods": [
            {
                "containers": [
                    {"last_termination": {"reason": "OOMKilled", "t": ten_min_before}},
                    {"last_termination": None},
                ]
            },
            {"containers": [{}]},
        ],
        "metrics_status": {"sampled_at": ten_min_before},
    }
    (tmp_path / "cluster_snapshot.json").write_text(json.dumps(snap))
    settings.CLUSTER_FIXTURES_DIR = tmp_path
    out = snapshot.load_fixture("cluster_snapshot.json")
    expected = datetime.now(UTC) - timedelta(minutes=10)
    for ts in (
        out["events"][0]["t"],
        out["chaos"][0]["started"],
        out["pods"][0]["containers"][0]["last_termination"]["t"],
        out["metrics_status"]["sampled_at"],
    ):
        assert abs((datetime.fromisoformat(ts) - expected).total_seconds()) < 5
    assert out["pods"][0]["containers"][1]["last_termination"] is None
    assert out["source"] == "fixture"
    assert abs((datetime.fromisoformat(out["t"]) - datetime.now(UTC)).total_seconds()) < 5


def test_load_fixture_overview_only_moves_t(tmp_path: Path, settings: Any) -> None:
    over = {
        "t": "2026-01-01T00:00:00+00:00",
        "source": "x",
        "services": [{"service": "frontend"}],
        "graph": {"edges": []},
    }
    (tmp_path / "cluster_overview.json").write_text(json.dumps(over))
    settings.CLUSTER_FIXTURES_DIR = tmp_path
    out = snapshot.load_fixture("cluster_overview.json")
    assert out["source"] == "fixture" and out["t"] != over["t"]
    assert out["services"] == over["services"] and out["graph"] == over["graph"]


class FakeOverviewBuilder:
    """`build` carries features-v3 units (mem in MiB, error = failed calls per minute); `build_slo_all`
    carries the SLO series: a flat reference before `now - 2m`, `latest` at the measurement."""

    slo_window = "2m"

    def __init__(self, ref_p99: dict[str, float], latest: dict[str, dict[str, float]]) -> None:
        self.ref_p99 = ref_p99
        self.latest = latest

    def build(self, start: datetime, end: datetime, step_s: int = 15) -> Any:
        row: dict[str, float] = {"time": end.timestamp()}
        for s in SERVICES:
            row |= {f"{s.name}_cpu": 0.05, f"{s.name}_mem": 120.0, f"{s.name}_latency-50": 1.0}
            row |= {f"{s.name}_latency-99": 999.0, f"{s.name}_error": 1.33}
        return pd.DataFrame([row])

    def build_slo_all(self, start: datetime, end: datetime, step_s: int = 15) -> Any:
        if end <= NOW - timedelta(minutes=2):  # the reference window
            cols = {f"{s}_latency-99": [v] * 30 for s, v in self.ref_p99.items()}
            return pd.DataFrame({"time": list(range(30)), **cols})
        row: dict[str, float] = {"time": end.timestamp()}
        for s, m in self.latest.items():
            row |= {f"{s}_latency-99": m["p99"], f"{s}_error": m["err"], f"{s}_calls": m["calls"]}
        return pd.DataFrame([row])


def test_services_now_judges_like_the_slo_checker() -> None:
    builder = FakeOverviewBuilder(
        ref_p99={"frontend": 20.0, "checkoutservice": 12.0, "paymentservice": 1.0},
        latest={
            "frontend": {"p99": 50.0, "err": 0.0, "calls": 600.0},  # > max(1.2 x 20, 20 + 10) ms
            "checkoutservice": {"p99": 140.0, "err": 0.0, "calls": 20.0},  # too few calls (ADR-027)
            "paymentservice": {"p99": 1.0, "err": 0.0, "calls": 80.0},
        },
    )
    policy = PolicyConfig.load(settings.CONFIGS_DIR / "policy.yaml")
    rows = {r["service"]: r for r in _services_now(builder, policy, NOW)}  # type: ignore[arg-type]

    assert rows["frontend"]["degraded"] and rows["frontend"]["p99_ref_ms"] == 20.0
    assert rows["checkoutservice"]["insufficient_data"] and not rows["checkoutservice"]["degraded"]
    # error = 1.33 failed calls/min in the feature matrix must not read as 133 %
    assert rows["paymentservice"]["error_rate"] == 0.0 and not rows["paymentservice"]["degraded"]
    assert rows["paymentservice"]["mem_bytes"] == 120.0 * 2**20
    assert rows["loadgenerator"]["p99_ms"] is None and rows["loadgenerator"]["p99_ref_ms"] is None
