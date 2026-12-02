"""Cluster overview for the UI: nodes, per-service SLO now vs the healthy reference, dependency graph.

Read-only: viewer kubeconfig + Prometheus + Jaeger through rcagent_core clients. Cached briefly so a
polling SPA never hammers the stand.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

from django.conf import settings
from django.core.cache import cache
from kubernetes import client as k8s_client
from kubernetes import config as k8s_config
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response

from apps.cluster.snapshot import build_snapshot, load_fixture
from rcagent_core.catalog import SERVICES
from rcagent_core.detector import DetectorConfig
from rcagent_core.features import FeatureMatrixBuilder
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import Baseline
from rcagent_core.slo import SloChecker
from rcagent_core.telemetry.jaeger import JaegerClient
from rcagent_core.telemetry.prometheus import PrometheusClient, PrometheusError

CACHE_KEY = "cluster-overview"
SNAPSHOT_KEY = "cluster-snapshot"
REFERENCE_MINUTES = 30
P99_PERCENTILE = 90.0  # same statistic as the runner's baseline (ADR-019)


def _auth() -> tuple[str, str] | None:
    if settings.INGRESS_USER and settings.INGRESS_PASSWORD:
        return (settings.INGRESS_USER, settings.INGRESS_PASSWORD)
    return None


def _reference(builder: FeatureMatrixBuilder, now: datetime) -> Baseline:
    """Healthy reference p99 per service: P99_PERCENTILE of the SLO series over the last
    REFERENCE_MINUTES (the most recent 2 minutes excluded) — the statistic the runner's baseline uses
    (ADR-019), over a window long enough that one slow call does not move it."""
    t_from = now - timedelta(minutes=REFERENCE_MINUTES + 2)
    t_to = now - timedelta(minutes=2)
    ref = builder.build_slo_all(t_from, t_to, step_s=60)
    p99: dict[str, float] = {}
    for svc in SERVICES:
        col = f"{svc.name}_latency-99"
        value = float(ref[col].quantile(P99_PERCENTILE / 100)) if col in ref else math.nan
        p99[svc.name] = 0.0 if math.isnan(value) else value  # 0 = no reference; judged on errors only
    return Baseline(t_from=t_from, t_to=t_to, p99_ms=p99, error_rate={}, rps={}, p99_statistic="p90")


def _services_now(builder: FeatureMatrixBuilder, policy: PolicyConfig, now: datetime) -> list[dict[str, Any]]:
    """Per-service row; `degraded` = unhealthy by the loop's SLO checker (policy.yaml, ADR-025/027).

    p99 and the error ratio come from that check (SLO series, detector rate window); cpu, memory and
    p50 from the last row of the feature matrix, whose `mem` is MiB and `error` an error *count* per
    minute (features-v3) — hence neither is read from there as bytes or as a ratio.
    """
    baseline = _reference(builder, now)
    check = SloChecker(builder, policy, clock=lambda: now).measure(baseline, seq=0)
    last = builder.build(now - timedelta(minutes=2), now).iloc[-1]
    rows = []
    for svc in SERVICES:
        ref = baseline.p99_ms[svc.name]
        rows.append(
            {
                "service": svc.name,
                "traced": svc.traced,
                "cpu_ratio": float(last[f"{svc.name}_cpu"]),
                "mem_bytes": float(last[f"{svc.name}_mem"]) * 2**20,
                "p50_ms": float(last[f"{svc.name}_latency-50"]),
                "p99_ms": check.p99_ms.get(svc.name),
                "p99_ref_ms": ref or None,
                "error_rate": check.error_rate.get(svc.name),
                "calls": check.calls.get(svc.name),
                "insufficient_data": svc.name in check.insufficient_data,
                "degraded": svc.name in check.unhealthy,
            }
        )
    return rows


def _nodes() -> list[dict[str, Any]]:
    try:
        api = k8s_client.CoreV1Api(k8s_config.new_client_from_config(config_file=settings.KUBECONFIG_VIEWER))
        out = []
        for n in api.list_node().items:
            conds = {c.type: c.status for c in n.status.conditions or []}
            out.append(
                {
                    "name": n.metadata.name,
                    "role": (n.metadata.labels or {}).get("role", ""),
                    "ready": conds.get("Ready") == "True",
                    "cpu_capacity": n.status.capacity.get("cpu"),
                    "memory_capacity": n.status.capacity.get("memory"),
                    "kubelet": n.status.node_info.kubelet_version,
                }
            )
        return out
    except Exception as exc:
        return [{"error": f"{type(exc).__name__}: {exc}"}]


def build_overview() -> dict[str, Any]:
    if settings.CLUSTER_SOURCE == "fixture":
        return load_fixture("cluster_overview.json")
    now = datetime.now(UTC).replace(microsecond=0)
    prom = PrometheusClient(settings.PROMETHEUS_URL, auth=_auth(), timeout_s=10, retries=2)
    builder = FeatureMatrixBuilder(prom)
    builder.slo_window = DetectorConfig.load(settings.CONFIGS_DIR / "detector.yaml").slo.rate_window
    policy = PolicyConfig.load(settings.CONFIGS_DIR / "policy.yaml")
    overview: dict[str, Any] = {"t": now.isoformat(), "nodes": _nodes()}
    try:
        slo = builder.build_slo(now - timedelta(minutes=2), now).iloc[-1]
        overview["frontend"] = {
            "p99_ms": float(slo["frontend_latency-99"]),
            "error_rate": float(slo["frontend_error"]),
            "rps": float(slo["frontend_rps"]),
        }
        overview["services"] = _services_now(builder, policy, now)
    except PrometheusError as exc:
        overview["error"] = str(exc)
    try:
        graph = JaegerClient(settings.JAEGER_URL, auth=_auth(), timeout_s=10, retries=2).dependencies(
            now, 600
        )
        overview["graph"] = {
            "nodes": sorted(graph.nodes),
            "edges": [{"parent": e.parent, "child": e.child, "calls": e.call_count} for e in graph.edges],
        }
    except Exception as exc:
        overview["graph"] = {"nodes": [], "edges": [], "error": str(exc)}
    return overview


@api_view(["GET"])
def overview_view(request: Request) -> Response:
    data = cache.get(CACHE_KEY)
    if data is None:
        data = build_overview()
        cache.set(CACHE_KEY, data, settings.CLUSTER_OVERVIEW_CACHE_SECONDS)
    return Response(data)


@api_view(["GET"])
def snapshot_view(request: Request) -> Response:
    data = cache.get(SNAPSHOT_KEY)
    if data is None:
        data = build_snapshot()
        cache.set(SNAPSHOT_KEY, data, settings.CLUSTER_OVERVIEW_CACHE_SECONDS)
    return Response(data)
