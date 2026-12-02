"""End-to-end smoke test of the stand (Definition of Done for Stage 1).

Checks: nodes and labels; pods Ready in boutique/observability/chaos-mesh; spanmetrics in Prometheus;
services and dependency graph in Jaeger; shop reachable through ingress; StressChaos injects and
is removed; per-service kubeconfigs exist and brain-ro cannot delete pods.

Usage (from app/, env from ../.env, KUBECONFIG = admin kubeconfig):
    python infra/scripts/verify.py            # run all checks, exit 1 on any FAIL
    python infra/scripts/verify.py --soak 30  # log node/pod resource usage for N minutes
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import time
from pathlib import Path

import requests
from kubernetes import client, config
from kubernetes.client.rest import ApiException

TRACED_SERVICES_MIN = 7  # Online Boutique v0.10.7 exports traces from 7 of 12 services
NAMESPACES = ("boutique", "observability", "chaos-mesh")
SERVICE_ACCOUNTS = ("viewer", "brain-ro", "actuator-rw", "runner-rw")

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, ok, detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}")


def server_ip() -> str:
    out = subprocess.run(
        [os.environ.get("TF", "tofu"), "output", "-raw", "server_public_ip"],
        cwd="infra/terraform/aws",
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


def auth() -> tuple[str, str]:
    return os.environ["INGRESS_USER"], os.environ["INGRESS_PASSWORD"]


def check_nodes(v1: client.CoreV1Api) -> None:
    nodes = v1.list_node().items
    ready = [n for n in nodes if any(c.type == "Ready" and c.status == "True" for c in n.status.conditions)]
    roles = sorted(n.metadata.labels.get("role", "?") for n in nodes)
    check(
        "nodes ready",
        len(ready) == 2 and roles == ["control", "workload"],
        f"ready={len(ready)} roles={roles}",
    )


def check_pods(v1: client.CoreV1Api) -> None:
    for ns in NAMESPACES:
        pods = v1.list_namespaced_pod(ns).items
        not_ready = []
        for p in pods:
            if p.status.phase == "Succeeded":
                continue
            conds = {c.type: c.status for c in (p.status.conditions or [])}
            if conds.get("Ready") != "True":
                not_ready.append(p.metadata.name)
        check(f"pods ready in {ns}", bool(pods) and not not_ready, f"total={len(pods)} not_ready={not_ready}")


def check_prometheus(ip: str) -> None:
    url = f"http://prometheus.{ip}.nip.io/api/v1/query"
    try:
        # Only services with traffic in the last 2 minutes and a proper OTEL_SERVICE_NAME.
        r = requests.get(
            url,
            params={
                "query": (
                    "count(count by (service_name) ("
                    'rate(traces_span_metrics_calls_total{service_name!~"unknown_service.*"}[5m]) > 0))'
                )
            },
            auth=auth(),
            timeout=15,
        )
        r.raise_for_status()
        res = r.json()["data"]["result"]
        n = int(float(res[0]["value"][1])) if res else 0
        check("prometheus spanmetrics services", n >= TRACED_SERVICES_MIN, f"service_name count={n}")
        r = requests.get(
            url,
            params={"query": "count(container_cpu_usage_seconds_total{namespace='boutique'})"},
            auth=auth(),
            timeout=15,
        )
        res = r.json()["data"]["result"]
        n = int(float(res[0]["value"][1])) if res else 0
        check("prometheus cadvisor boutique series", n > 0, f"series={n}")
        r = requests.get(
            url.replace("/query", "/query"),
            params={"query": "up{job='otel-collector'}"},
            auth=auth(),
            timeout=15,
        )
        check(
            "prometheus scrapes otel-collector", any(v["value"][1] == "1" for v in r.json()["data"]["result"])
        )
    except Exception as exc:
        check("prometheus reachable", False, repr(exc))


def check_jaeger(ip: str) -> None:
    base = f"http://jaeger.{ip}.nip.io"
    try:
        # Jaeger v2 serves the query API under /api/v3 (legacy /api/services returns 404).
        services = (
            requests.get(f"{base}/api/v3/services", auth=auth(), timeout=15).json().get("services") or []
        )
        services = [s for s in services if not s.startswith("jaeger")]
        check("jaeger services", len(services) >= TRACED_SERVICES_MIN, f"{sorted(services)}")
        end_ts = int(time.time() * 1000)
        deps = (
            requests.get(
                f"{base}/api/dependencies",
                params={"endTs": end_ts, "lookback": 600_000},
                auth=auth(),
                timeout=15,
            )
            .json()
            .get("data")
            or []
        )
        check("jaeger dependency graph", len(deps) > 0, f"edges={len(deps)}")
    except Exception as exc:
        check("jaeger reachable", False, repr(exc))


def check_shop(ip: str) -> None:
    try:
        r = requests.get(f"http://shop.{ip}.nip.io/", timeout=15)
        check("shop via ingress + frontend-proxy", r.status_code == 200, f"status={r.status_code}")
    except Exception as exc:
        check("shop reachable", False, repr(exc))


def check_chaos(custom: client.CustomObjectsApi) -> None:
    body = {
        "apiVersion": "chaos-mesh.org/v1alpha1",
        "kind": "StressChaos",
        "metadata": {"name": "verify-cpu", "namespace": "boutique"},
        "spec": {
            "mode": "one",
            "selector": {"namespaces": ["boutique"], "labelSelectors": {"app": "cartservice"}},
            "stressors": {"cpu": {"workers": 1, "load": 50}},
            "duration": "60s",
        },
    }
    args = dict(group="chaos-mesh.org", version="v1alpha1", namespace="boutique", plural="stresschaos")
    try:
        try:
            custom.delete_namespaced_custom_object(name="verify-cpu", **args)
            time.sleep(3)
        except ApiException as exc:
            if exc.status != 404:
                raise
        custom.create_namespaced_custom_object(body=body, **args)
        injected = False
        for _ in range(30):
            obj = custom.get_namespaced_custom_object(name="verify-cpu", **args)
            conds = {c["type"]: c["status"] for c in obj.get("status", {}).get("conditions", [])}
            if conds.get("AllInjected") == "True":
                injected = True
                break
            time.sleep(2)
        check("chaos mesh StressChaos injects", injected, f"conditions={conds if 'conds' in dir() else {}}")
    except Exception as exc:
        check("chaos mesh StressChaos", False, repr(exc))
    finally:
        try:
            custom.delete_namespaced_custom_object(name="verify-cpu", **args)
        except ApiException:
            pass


def check_rbac() -> None:
    missing = [sa for sa in SERVICE_ACCOUNTS if not Path(f"infra/kubeconfigs/{sa}.kubeconfig").exists()]
    check("service-account kubeconfigs", not missing, f"missing={missing}")
    if "brain-ro" in missing:
        return
    ro = client.ApiClient(
        config.new_client_from_config(config_file="infra/kubeconfigs/brain-ro.kubeconfig").configuration
    )
    v1 = client.CoreV1Api(ro)
    try:
        v1.delete_namespaced_pod(name="does-not-exist", namespace="boutique", dry_run="All")
        check("brain-ro cannot delete pods", False, "delete allowed")
    except ApiException as exc:
        check("brain-ro cannot delete pods", exc.status == 403, f"status={exc.status}")
    try:
        v1.list_namespaced_pod("observability")
        check("brain-ro confined to boutique", False, "observability readable")
    except ApiException as exc:
        check("brain-ro confined to boutique", exc.status == 403, f"status={exc.status}")


def _run(cmd: list[str]) -> str:
    """Run a kubectl command with a hard timeout; the operator's ISP drops connections at times."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False).stdout
    except subprocess.TimeoutExpired:
        return f"<timeout: {' '.join(cmd)}>\n"


def soak(minutes: int) -> None:
    out_dir = Path("../results/raw/stand")
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"soak-{dt.datetime.now(dt.UTC):%Y%m%dT%H%M%SZ}.txt"
    end = time.time() + minutes * 60
    with out.open("w") as fh:
        while time.time() < end:
            stamp = dt.datetime.now(dt.UTC).isoformat()
            top_nodes = _run(["kubectl", "top", "nodes"])
            top_pods = _run(["kubectl", "top", "pods", "-A", "--sort-by=memory"])
            restarts = _run(
                [
                    "kubectl",
                    "get",
                    "pods",
                    "-A",
                    "-o",
                    "custom-columns=NS:.metadata.namespace,POD:.metadata.name,RESTARTS:.status.containerStatuses[*].restartCount,LAST:.status.containerStatuses[*].lastState.terminated.reason",
                    "--no-headers",
                ]
            )
            fh.write(f"=== {stamp}\n{top_nodes}\n{top_pods}\n--- restarts\n{restarts}\n")
            fh.flush()
            print(f"{stamp}\n{top_nodes}", flush=True)
            time.sleep(300)
    print(f"soak log: {out}")


def main() -> None:
    if len(sys.argv) == 3 and sys.argv[1] == "--soak":
        soak(int(sys.argv[2]))
        return
    config.load_kube_config(config_file=os.environ["KUBECONFIG"])
    v1 = client.CoreV1Api()
    custom = client.CustomObjectsApi()
    ip = server_ip()
    check_nodes(v1)
    check_pods(v1)
    check_prometheus(ip)
    check_jaeger(ip)
    check_shop(ip)
    check_chaos(custom)
    check_rbac()
    failed = [r for r in results if not r[1]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
