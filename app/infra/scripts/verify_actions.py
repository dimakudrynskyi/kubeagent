"""Live verification of the four actuator actions on the stand (Stage 3, Task 6).

The script drives ONLY the actuator HTTP API (it starts `make actuator-dev` itself, so it can also
kill it for the crash test) and cross-checks every recorded "before"/"after" with read-only
observations through the admin kubeconfig (kubectl get / exec printenv) and Prometheus.

Steps (each with incident_id `verify-<ts>` and increasing seq):
  kill_switch  switch on → request refused with `kill_switch:` and no cluster change → switch off
  restart      restart_pod cartservice: pods replaced one by one, time to Ready; no undo (409)
  rollback     rollback_deployment productcatalogservice: template of the previous revision, then
               POST rollback rolls forward; images / env / template digest restored
  scale        scale_up cartservice 1 → 2 Ready, then rollback to 1
  traffic      traffic_limit frontend rps 3: ConfigMap + proxy restart, optional synthetic load through
               the shop Ingress (`--load-rps 0`: Locust only — since 06.10.2026 it enters through
               frontend-proxy, ADR-005), 429 share client-side and from Envoy stats, 5xx unchanged;
               then rollback
  crash        scale_up cartservice, SIGKILL the actuator after the replicas patch landed (during
               wait_ready), restart it, record what startup recovery did; then rollback

Output: ../results/raw/stand/actions-verify-<ts>.json (never overwritten).

Cleanup: whatever happens, the `finally` block restarts the actuator if it died, rolls back every
applied action that is not rolled back, switches the kill switch off, stops the actuator and compares
the stand with the baseline snapshot (exit 1 on any difference).

Usage (from app/; the script reads ../.env itself: ACTUATOR_TOKEN, PROMETHEUS_URL, INGRESS_*):
    uv run python infra/scripts/verify_actions.py --shop-url http://shop.<EIP>.nip.io
    uv run python infra/scripts/verify_actions.py --steps traffic --load-rps 0 --load-s 90
"""

from __future__ import annotations

import collections
import datetime as dt
import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import requests
import typer
from kubernetes import client, config

from rcagent_actuator.k8s import template_digest
from rcagent_core.features import shed_rate_429_query

APP_DIR = Path(__file__).resolve().parents[2]
ADMIN_KUBECONFIG = APP_DIR / "infra" / "kubeconfigs" / "admin.kubeconfig"
NS = "boutique"
PROXY = "frontend-proxy"
PROXY_CM = "frontend-proxy-config"

cli = typer.Typer(add_completion=False)


def now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def iso(t: dt.datetime) -> str:
    return t.isoformat()


# ---------------------------------------------------------------------------- observation (read-only)


def kubectl(*args: str) -> str:
    env = {**os.environ, "KUBECONFIG": str(ADMIN_KUBECONFIG)}
    return subprocess.run(
        ["kubectl", "-n", NS, *args], env=env, capture_output=True, text=True, check=True
    ).stdout


def kjson(*args: str) -> Any:
    return json.loads(kubectl("get", *args, "-o", "json"))


class Observer:
    """Admin-kubeconfig reads only: deployment view equal in shape to the actuator's `before`."""

    def __init__(self) -> None:
        api_client = config.new_client_from_config(config_file=str(ADMIN_KUBECONFIG))
        self.api_client = api_client
        self.apps = client.AppsV1Api(api_client)
        self.core = client.CoreV1Api(api_client)

    def deployment(self, name: str) -> dict[str, Any]:
        d = self.apps.read_namespaced_deployment(name, NS)
        c = d.spec.template.spec.containers
        pods = self.core.list_namespaced_pod(NS, label_selector=f"app={name}").items
        live = [
            p.metadata.name
            for p in pods
            if p.metadata.deletion_timestamp is None and (p.status.phase not in ("Succeeded", "Failed"))
        ]
        ready = [
            p.metadata.name
            for p in pods
            if p.metadata.name in live
            and any(cd.type == "Ready" and cd.status == "True" for cd in (p.status.conditions or []))
        ]
        return {
            "replicas": d.spec.replicas,
            "ready_replicas": d.status.ready_replicas or 0,
            "revision": int((d.metadata.annotations or {}).get("deployment.kubernetes.io/revision", "0")),
            "images": {x.name: x.image for x in c},
            "env": {x.name: {e.name: e.value for e in (x.env or []) if e.value is not None} for x in c},
            "template_digest": template_digest(self.api_client.sanitize_for_serialization(d.spec.template)),
            "restarted_at": (d.spec.template.metadata.annotations or {}).get("rcagent/restartedAt"),
            "pods": sorted(live),
            "ready_pods": sorted(ready),
        }

    def rate_limit_rps(self) -> str:
        return str(self.core.read_namespaced_config_map(PROXY_CM, NS).data["rate_limit_rps"])

    def proxy_env_rps(self) -> str:
        """The value Envoy actually started with (env from configMapKeyRef), read in the running pod."""
        return kubectl("exec", f"deploy/{PROXY}", "--", "printenv", "RATE_LIMIT_RPS").strip()

    def wait_ready(self, name: str, timeout_s: int = 300) -> float:
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout_s:
            s = self.deployment(name)
            if s["ready_replicas"] == s["replicas"] and len(s["ready_pods"]) == s["replicas"] == len(
                s["pods"]
            ):
                return time.monotonic() - t0
            time.sleep(1)
        raise TimeoutError(f"{name} not Ready within {timeout_s}s")


class Prom:
    def __init__(self) -> None:
        self.url = os.environ["PROMETHEUS_URL"]
        self.auth = (os.environ["INGRESS_USER"], os.environ["INGRESS_PASSWORD"])

    def query(self, expr: str, at: dt.datetime | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"query": expr}
        if at is not None:
            params["time"] = at.timestamp()
        r = requests.get(f"{self.url}/api/v1/query", params=params, auth=self.auth, timeout=30)
        r.raise_for_status()
        return list(r.json()["data"]["result"])

    def scalar(self, expr: str, at: dt.datetime | None = None) -> float | None:
        res = self.query(expr, at)
        return float(res[0]["value"][1]) if res else None


# ---------------------------------------------------------------------------- actuator process + API


class Actuator:
    def __init__(self, url: str, token: str, log_dir: Path) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.log_dir = log_dir
        self.proc: subprocess.Popen[bytes] | None = None
        self.starts: list[dict[str, Any]] = []
        self.applied: list[str] = []  # action ids that may have changed the cluster

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def alive(self) -> bool:
        try:
            return requests.get(f"{self.url}/health", timeout=2).ok
        except requests.RequestException:
            return False

    def start(self) -> float:
        """Start `make actuator-dev`; refuses while any actuator (ours or another) still answers."""
        if (self.proc is not None and self.proc.poll() is None) or self.alive():
            raise RuntimeError("an actuator is still running; refusing to start a second one")
        self.log_dir.mkdir(parents=True, exist_ok=True)
        log = (self.log_dir / f"actuator-{now():%Y%m%dT%H%M%SZ}.log").open("ab")
        env = {**os.environ, "ACTUATOR_TOKEN": self.token}
        t0 = time.monotonic()
        self.proc = subprocess.Popen(
            ["make", "actuator-dev"], cwd=APP_DIR, env=env, stdout=log, stderr=log, start_new_session=True
        )
        while time.monotonic() - t0 < 400:  # startup recovery may run before the API answers
            try:
                if requests.get(f"{self.url}/health", timeout=2).ok:
                    took = time.monotonic() - t0
                    self.starts.append({"t": iso(now()), "startup_s": round(took, 2)})
                    return took
            except requests.ConnectionError:
                pass
            if self.proc.poll() is not None:
                raise RuntimeError(f"actuator exited with {self.proc.returncode}; see {log.name}")
            time.sleep(0.5)
        raise TimeoutError("actuator did not become healthy")

    def kill(self, sig: int = signal.SIGKILL) -> None:
        if self.proc is not None and self.proc.poll() is None:
            os.killpg(self.proc.pid, sig)
            self.proc.wait(timeout=30)
        self.proc = None

    def health(self) -> dict[str, Any]:
        return dict(requests.get(f"{self.url}/health", timeout=10).json())

    def post_action(self, body: dict[str, Any], timeout: float = 900) -> tuple[int, dict[str, Any], float]:
        t0 = time.monotonic()
        r = requests.post(f"{self.url}/actions", json=body, headers=self.headers, timeout=timeout)
        rec = r.json()
        if rec.get("action_id") and rec.get("state") not in ("refused",):
            self.applied.append(rec["action_id"])
        return r.status_code, rec, time.monotonic() - t0

    def rollback(self, action_id: str) -> tuple[int, dict[str, Any], float]:
        t0 = time.monotonic()
        r = requests.post(f"{self.url}/actions/{action_id}/rollback", headers=self.headers, timeout=900)
        return r.status_code, r.json(), time.monotonic() - t0

    def get(self, action_id: str) -> dict[str, Any]:
        return dict(requests.get(f"{self.url}/actions/{action_id}", headers=self.headers, timeout=10).json())

    def list(self, incident_id: str) -> list[dict[str, Any]]:
        r = requests.get(
            f"{self.url}/actions", params={"incident_id": incident_id}, headers=self.headers, timeout=10
        )
        return list(r.json())

    def kill_switch(self, enabled: bool, reason: str) -> dict[str, Any]:
        body = {"enabled": enabled, "reason": reason, "changed_by": "verify_actions"}
        return dict(
            requests.post(f"{self.url}/kill-switch", json=body, headers=self.headers, timeout=10).json()
        )


def _duration(rec: dict[str, Any], start: str = "t_before_recorded", end: str = "t_done") -> float | None:
    if rec.get(start) and rec.get(end):
        return round(
            (dt.datetime.fromisoformat(rec[end]) - dt.datetime.fromisoformat(rec[start])).total_seconds(), 2
        )
    return None


def _subset(d: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: d.get(k) for k in keys}


# ---------------------------------------------------------------- synthetic load through the proxy


def synthetic_load(url: str, rps: float, seconds: int, ready_probe: Observer) -> dict[str, Any]:
    """GET `url` at `rps` for `seconds` (threads), counting status codes; polls proxy readiness."""
    codes: collections.Counter[str] = collections.Counter()
    lock = threading.Lock()
    not_ready_samples = 0
    samples = 0

    def one() -> None:
        try:
            code = str(requests.get(url, timeout=10).status_code)
        except requests.RequestException as exc:
            code = type(exc).__name__
        with lock:
            codes[code] += 1

    threads: list[threading.Thread] = []
    t0 = time.monotonic()
    next_probe = t0
    i = 0
    while time.monotonic() - t0 < seconds:
        due = t0 + i / rps if rps > 0 else float("inf")
        if rps > 0 and time.monotonic() >= due:  # rps 0: background (Locust) load only
            th = threading.Thread(target=one, daemon=True)
            th.start()
            threads.append(th)
            i += 1
        if time.monotonic() >= next_probe:
            s = ready_probe.deployment(PROXY)
            samples += 1
            not_ready_samples += int(len(s["ready_pods"]) < s["replicas"])
            next_probe += 2
        time.sleep(0.005)
    for th in threads:
        th.join(15)
    total = sum(codes.values())
    return {
        "url": url,
        "target_rps": rps,
        "seconds": seconds,
        "requests": total,
        "codes": dict(codes),
        "share_429": round(codes.get("429", 0) / total, 4) if total else None,
        "share_5xx": round(sum(v for k, v in codes.items() if k.startswith("5")) / total, 4)
        if total
        else None,
        "proxy_not_ready_samples": not_ready_samples,
        "proxy_ready_samples_total": samples,
    }


# ---------------------------------------------------------------------------- steps


class Run:
    def __init__(self, act: Actuator, obs: Observer, prom: Prom, incident: str, shop_url: str) -> None:
        self.act, self.obs, self.prom, self.incident, self.shop_url = act, obs, prom, incident, shop_url
        self.seq = 0

    def body(self, action: str, target: str, **params: Any) -> dict[str, Any]:
        self.seq += 1
        return {
            "incident_id": self.incident,
            "seq": self.seq,
            "action": action,
            "target": target,
            "params": params,
            "requested_by": "verify_actions",
        }

    def kill_switch(self) -> dict[str, Any]:
        before = self.obs.deployment("cartservice")
        on = self.act.kill_switch(True, "verify_actions kill-switch test")
        code, rec, wall = self.act.post_action(self.body("scale_up", "cartservice"))
        after = self.obs.deployment("cartservice")
        off = self.act.kill_switch(False, "verify_actions done")
        return {
            "kill_switch_on": on,
            "http": code,
            "state": rec["state"],
            "error": rec["error"],
            "refused_with_prefix": rec["state"] == "refused" and str(rec["error"]).startswith("kill_switch:"),
            "before_empty": rec["before"] == {},
            "cluster_unchanged": _subset(before, ("replicas", "revision", "pods"))
            == _subset(after, ("replicas", "revision", "pods")),
            "wall_s": round(wall, 2),
            "kill_switch_off": off,
        }

    def restart(self, target: str = "cartservice") -> dict[str, Any]:
        k_before = self.obs.deployment(target)
        code, rec, wall = self.act.post_action(self.body("restart_pod", target))
        k_after = self.obs.deployment(target)
        rb_code, _, _ = self.act.rollback(rec["action_id"])
        return {
            "action_id": rec["action_id"],
            "http": code,
            "state": rec["state"],
            "error": rec["error"],
            "before_matches_kubectl": rec["before"]["pods"] == k_before["pods"]
            and rec["before"]["revision"] == k_before["revision"]
            and rec["before"]["replicas"] == k_before["replicas"],
            "pods_before": k_before["pods"],
            "pods_after": k_after["pods"],
            "all_pods_replaced": set(k_before["pods"]).isdisjoint(k_after["pods"]),
            "revision_unchanged": k_after["revision"] == k_before["revision"],
            "ready_after": k_after["ready_replicas"] == k_after["replicas"],
            "time_to_ready_s": _duration(rec),
            "wall_s": round(wall, 2),
            "rollback_http": rb_code,  # 409: restart_pod has no undo
        }

    def rollback(self, target: str = "productcatalogservice") -> dict[str, Any]:
        k_before = self.obs.deployment(target)
        code, rec, wall = self.act.post_action(self.body("rollback_deployment", target))
        k_after = self.obs.deployment(target)
        out: dict[str, Any] = {
            "action_id": rec["action_id"],
            "http": code,
            "state": rec["state"],
            "error": rec["error"],
            "before_matches_kubectl": _subset(rec["before"], ("revision", "images", "env", "template_digest"))
            == _subset(k_before, ("revision", "images", "env", "template_digest")),
            "revision_before": k_before["revision"],
            "revision_after": k_after["revision"],
            "target_replicaset": rec["after"].get("replicaset"),
            "template_changed": k_after["template_digest"] != k_before["template_digest"],
            "after_matches_kubectl": rec["after"].get("template_digest") == k_after["template_digest"],
            "time_to_ready_s": _duration(rec),
            "wall_s": round(wall, 2),
        }
        rb_code, rb, _ = self.act.rollback(rec["action_id"])
        k_back = self.obs.deployment(target)
        out.update(
            {
                "rollback_http": rb_code,
                "rollback_restored": rb.get("restored"),
                "rollback_error": rb.get("error"),
                "revision_after_rollback": k_back["revision"],
                "state_equals_before": _subset(k_back, ("images", "env", "template_digest", "replicas"))
                == _subset(k_before, ("images", "env", "template_digest", "replicas")),
                "time_to_roll_back_s": _duration(rb, "t_start", "t_end"),
                "final_state": self.act.get(rec["action_id"])["state"],
            }
        )
        return out

    def scale(self, target: str = "cartservice") -> dict[str, Any]:
        k_before = self.obs.deployment(target)
        code, rec, wall = self.act.post_action(self.body("scale_up", target))
        k_after = self.obs.deployment(target)
        out: dict[str, Any] = {
            "action_id": rec["action_id"],
            "http": code,
            "state": rec["state"],
            "error": rec["error"],
            "before_matches_kubectl": rec["before"]["replicas"] == k_before["replicas"],
            "replicas_before": k_before["replicas"],
            "replicas_after": k_after["replicas"],
            "ready_after": k_after["ready_replicas"],
            "time_to_ready_s": _duration(rec),
            "wall_s": round(wall, 2),
        }
        rb_code, rb, _ = self.act.rollback(rec["action_id"])
        settle = self.obs.wait_ready(target)
        k_back = self.obs.deployment(target)
        out.update(
            {
                "rollback_http": rb_code,
                "rollback_restored": rb.get("restored"),
                "replicas_after_rollback": k_back["replicas"],
                "state_equals_before": k_back["replicas"] == k_before["replicas"]
                and k_back["template_digest"] == k_before["template_digest"],
                "time_to_roll_back_s": _duration(rb, "t_start", "t_end"),
                "settle_after_rollback_s": round(settle, 2),
                "final_state": self.act.get(rec["action_id"])["state"],
            }
        )
        return out

    def _envoy(self, at: dt.datetime, window: str) -> dict[str, Any]:
        pre = 'envoy_http_conn_manager_prefix="frontend"'
        return {
            "rq_total": self.prom.scalar(
                f"sum(increase(envoy_http_downstream_rq_xx{{{pre}}}[{window}]))", at
            ),
            "rq_4xx": self.prom.scalar(
                f'sum(increase(envoy_http_downstream_rq_xx{{{pre},envoy_response_code_class="4"}}[{window}]))',
                at,
            ),
            "rq_5xx": self.prom.scalar(
                f'sum(increase(envoy_http_downstream_rq_xx{{{pre},envoy_response_code_class="5"}}[{window}]))',
                at,
            ),
            "rate_limited": self.prom.scalar(
                f"sum(increase(envoy_http_local_rate_limit_rate_limited[{window}]))", at
            ),
            "shed_rate_429_query": self.prom.scalar(shed_rate_429_query(window), at),
            "frontend_server_spans": self.prom.scalar(
                "sum(increase(traces_span_metrics_calls_total"
                f'{{span_kind="SPAN_KIND_SERVER",service_name="frontend"}}[{window}]))',
                at,
            ),
            "frontend_error_spans": self.prom.scalar(
                "sum(increase(traces_span_metrics_calls_total{span_kind="
                f'"SPAN_KIND_SERVER",service_name="frontend",status_code="STATUS_CODE_ERROR"}}[{window}]))'
                " or vector(0)",
                at,
            ),
        }

    def traffic(self, rps: int, load_rps: float, load_s: int) -> dict[str, Any]:
        k_before = self.obs.deployment(PROXY)
        cm_before = self.obs.rate_limit_rps()
        env_before = self.obs.proxy_env_rps()
        code, rec, wall = self.act.post_action(self.body("traffic_limit", "frontend", rps=rps))
        k_after = self.obs.deployment(PROXY)
        out: dict[str, Any] = {
            "action_id": rec["action_id"],
            "http": code,
            "state": rec["state"],
            "error": rec["error"],
            "before_matches_kubectl": rec["before"].get("rate_limit_rps") == cm_before
            and rec["before"].get("proxy_restarted_at") == k_before["restarted_at"],
            "rate_limit_before": cm_before,
            "proxy_env_before": env_before,
            "configmap_after": self.obs.rate_limit_rps(),
            "proxy_env_after": self.obs.proxy_env_rps(),
            "proxy_pods_replaced": set(k_before["pods"]).isdisjoint(k_after["pods"]),
            "time_to_ready_s": _duration(rec),
            "wall_s": round(wall, 2),
        }
        # Baseline window: the same load length without a limit is not generated (the limit is on);
        # compare against Envoy counters of the same length right before the load.
        t_load0 = now()
        out["envoy_before_load"] = self._envoy(t_load0, f"{load_s}s")
        out["load"] = synthetic_load(f"{self.shop_url}/_healthz", load_rps, load_s, self.obs)
        time.sleep(35)  # two scrape intervals so the counters cover the whole load window
        t_load1 = t_load0 + dt.timedelta(seconds=load_s + 30)
        out["envoy_during_load"] = self._envoy(t_load1, f"{load_s + 30}s")
        out["shed_rate_429_series"] = [
            {"metric": r["metric"], "value": r["value"][1]}
            for r in self.prom.query("envoy_http_local_rate_limit_rate_limited")
        ]
        rb_code, rb, _ = self.act.rollback(rec["action_id"])
        k_back = self.obs.deployment(PROXY)
        out.update(
            {
                "rollback_http": rb_code,
                "rollback_restored": rb.get("restored"),
                "rollback_error": rb.get("error"),
                "configmap_after_rollback": self.obs.rate_limit_rps(),
                "proxy_env_after_rollback": self.obs.proxy_env_rps(),
                "proxy_ready_after_rollback": len(k_back["ready_pods"]) == k_back["replicas"],
                "time_to_roll_back_s": _duration(rb, "t_start", "t_end"),
                "final_state": self.act.get(rec["action_id"])["state"],
            }
        )
        out["state_equals_before"] = (
            out["configmap_after_rollback"] == cm_before and out["proxy_env_after_rollback"] == env_before
        )
        return out

    def crash(self, target: str = "cartservice") -> dict[str, Any]:
        k_before = self.obs.deployment(target)
        body = self.body("scale_up", target)
        holder: dict[str, Any] = {}

        def post() -> None:
            try:
                holder["result"] = self.act.post_action(body, timeout=600)
            except requests.RequestException as exc:  # the server is killed under the request
                holder["error"] = type(exc).__name__

        th = threading.Thread(target=post, daemon=True)
        t0 = time.monotonic()
        th.start()
        # kill once the replicas patch is visible in the cluster, i.e. inside wait_ready
        killed_at_state = None
        while time.monotonic() - t0 < 120:
            if self.obs.deployment(target)["replicas"] == k_before["replicas"] + 1:
                rows = self.act.list(self.incident)
                killed_at_state = next((r["state"] for r in rows if r["seq"] == body["seq"]), None)
                self.act.kill(signal.SIGKILL)
                break
            time.sleep(0.2)
        t_kill = time.monotonic() - t0
        th.join(30)
        k_at_kill = self.obs.deployment(target)
        startup_s = self.act.start()
        rows = [r for r in self.act.list(self.incident) if r["seq"] == body["seq"]]
        rec = rows[0] if rows else {}
        if rec.get("action_id") and rec["action_id"] not in self.act.applied:
            self.act.applied.append(rec["action_id"])
        out: dict[str, Any] = {
            "action_id": rec.get("action_id"),
            "killed_after_s": round(t_kill, 2),
            "state_when_killed": killed_at_state,
            "client_error": holder.get("error"),
            "replicas_when_killed": k_at_kill["replicas"],
            "restart_startup_s": round(startup_s, 2),
            "state_after_recovery": rec.get("state"),
            "error_after_recovery": rec.get("error"),
            "after_after_recovery": rec.get("after"),
            "recovery_outcome": {
                "done": "finished (cluster matched the action's target: recorded as done)",
                "rolled_back": "undone (partial state)",
                "failed": "closed as failed",
            }.get(str(rec.get("state")), str(rec.get("state"))),
        }
        if rec.get("state") in ("done", "failed") and rec.get("undo"):
            rb_code, rb, _ = self.act.rollback(rec["action_id"])
            self.obs.wait_ready(target)
            k_back = self.obs.deployment(target)
            out.update(
                {
                    "rollback_http": rb_code,
                    "rollback_restored": rb.get("restored"),
                    "replicas_after_rollback": k_back["replicas"],
                    "state_equals_before": k_back["replicas"] == k_before["replicas"],
                    "time_to_roll_back_s": _duration(rb, "t_start", "t_end"),
                }
            )
        return out


def load_env_file(path: Path) -> None:
    """Fill missing variables from ../.env (values are never printed)."""
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def cleanup(act: Actuator, obs: Observer, incident: str) -> dict[str, Any]:
    """Leave the stand as found: restart the actuator if it died, roll back every applied action that
    is not rolled back yet, switch the kill switch off, stop the actuator."""
    out: dict[str, Any] = {"rolled_back": [], "errors": []}
    try:
        if not act.alive():
            act.kill(signal.SIGKILL)
            act.start()
        ids = list(dict.fromkeys(act.applied + [r["action_id"] for r in act.list(incident)]))
        for aid in ids:
            rec = act.get(aid)
            if rec.get("state") in ("done", "failed") and rec.get("undo") is not None:
                code, rb, _ = act.rollback(aid)
                out["rolled_back"].append({"action_id": aid, "http": code, "restored": rb.get("restored")})
        out["kill_switch"] = act.kill_switch(False, "verify_actions cleanup")
    except Exception as exc:
        out["errors"].append(f"{type(exc).__name__}: {exc}")
    finally:
        act.kill(signal.SIGTERM)
    out["actuator_stopped"] = not act.alive()
    return out


def snapshot(obs: Observer) -> dict[str, Any]:
    deps = kjson("deploy")["items"]
    return {
        "deployments": {
            d["metadata"]["name"]: {
                "replicas": d["spec"]["replicas"],
                "ready": d["status"].get("readyReplicas", 0),
                "images": [c["image"] for c in d["spec"]["template"]["spec"]["containers"]],
            }
            for d in deps
        },
        "rate_limit_rps": obs.rate_limit_rps(),
    }


@cli.command()
def main(  # noqa: PLR0917 (Typer options)
    steps: str = typer.Option("kill_switch,restart,rollback,scale,traffic,crash", help="comma-separated"),
    actuator_url: str = "http://127.0.0.1:8011",
    traffic_rps: int = typer.Option(3, help="limit applied by traffic_limit"),
    load_rps: float = typer.Option(8.0, help="synthetic rps via the shop Ingress; 0 = Locust only"),
    load_s: int = typer.Option(60, help="measurement (and synthetic load) duration"),
    out_dir: Path = APP_DIR.parent / "results" / "raw" / "stand",
    shop_url: str = typer.Option("", envvar="SHOP_URL", help="shop Ingress URL (for load-rps > 0)"),
) -> None:
    load_env_file(APP_DIR.parent / ".env")
    ts = f"{now():%Y%m%dT%H%M%SZ}"
    token = os.environ.get("ACTUATOR_TOKEN", "")
    if not token:
        raise typer.BadParameter("ACTUATOR_TOKEN missing in ../.env")
    if load_rps > 0 and not shop_url:
        raise typer.BadParameter("--shop-url (or SHOP_URL) is required for synthetic load")
    obs, prom = Observer(), Prom()
    act = Actuator(actuator_url, token, APP_DIR / ".dev")
    record: dict[str, Any] = {
        "kind": "actions-verify",
        "t_start": iso(now()),
        "incident_id": f"verify-{ts}",
        "actuator": "make actuator-dev (sqlite app/.dev/actuator.db, kubeconfig actuator-rw)",
        "observer": "kubectl / kubernetes client with the admin kubeconfig (reads, exec printenv only)",
        "params": {"traffic_rps": traffic_rps, "load_rps": load_rps, "load_s": load_s, "shop_url": shop_url},
        "baseline": snapshot(obs),
        "steps": {},
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"actions-verify-{ts}.json"
    run = Run(act, obs, prom, record["incident_id"], shop_url)
    try:
        record["actuator_startup_s"] = round(act.start(), 2)
        record["health"] = act.health()
        for step in [s.strip() for s in steps.split(",") if s.strip()]:
            typer.echo(f"--- {step}")
            t0 = now()
            try:
                if step == "traffic":
                    result = run.traffic(traffic_rps, load_rps, load_s)
                else:
                    result = getattr(run, step)()
            except Exception as exc:  # record and continue: the stand is restored at the end
                result = {"exception": f"{type(exc).__name__}: {exc}"}
            result["t_start"], result["t_end"] = iso(t0), iso(now())
            record["steps"][step] = result
            typer.echo(json.dumps(result, indent=1, default=str)[:2500])
        record["actions"] = act.list(record["incident_id"])
        record["kill_switch_final"] = act.kill_switch(False, "verify_actions end")
    finally:
        record["cleanup"] = cleanup(act, obs, record["incident_id"])
        record["final"] = snapshot(obs)
        record["t_end"] = iso(now())
        record["final_equals_baseline"] = record["final"] == record["baseline"]
        with out_path.open("x") as f:  # raw results are never overwritten
            json.dump(record, f, indent=2, default=str)
        typer.echo(f"written {out_path}")
    if not record["final_equals_baseline"]:
        typer.echo("stand differs from the baseline after cleanup", err=True)
        raise typer.Exit(1)


if __name__ == "__main__":
    cli()
