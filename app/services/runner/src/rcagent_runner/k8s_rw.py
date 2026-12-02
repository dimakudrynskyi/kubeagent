"""Deployment writes needed by the runner's bad-deploy fault (ServiceAccount runner-rw).

The actuator has its own, separately scoped writer in Stage 3; the runner only patches env
variables to simulate a faulty deployment and restores them afterwards.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kubernetes import client, config

from rcagent_core.logging import get_logger
from rcagent_core.telemetry.k8s import K8S_REQUEST_TIMEOUT_S
from rcagent_runner.integrity import template_digest

log = get_logger(__name__)


class RolloutError(RuntimeError):
    pass


class K8sWriter:
    def __init__(self, kubeconfig: Path | str, namespace: str = "boutique") -> None:
        api_client = config.new_client_from_config(config_file=str(kubeconfig))
        api_client.configuration.retries = 5  # transient disconnects (operator ISP) must not fail a step
        self.apps = client.AppsV1Api(api_client)
        self.core = client.CoreV1Api(api_client)
        self.namespace = namespace

    def revision(self, deployment: str) -> int:
        d = self.apps.read_namespaced_deployment(
            deployment, self.namespace, _request_timeout=K8S_REQUEST_TIMEOUT_S
        )
        return int((d.metadata.annotations or {}).get("deployment.kubernetes.io/revision", "0"))

    def revisions(self) -> dict[str, int]:
        """Revision of every Deployment in the namespace (`deployment.kubernetes.io/revision`).

        Snapshotted right before an injection and passed to the brain as observable change data
        (`IncidentRecord.revisions_at_start`); runner-rw may list deployments."""
        out: dict[str, int] = {}
        for d in self.apps.list_namespaced_deployment(
            self.namespace, _request_timeout=K8S_REQUEST_TIMEOUT_S
        ).items:
            rev = (d.metadata.annotations or {}).get("deployment.kubernetes.io/revision")
            if rev is not None:
                out[d.metadata.name] = int(rev)
        return dict(sorted(out.items()))

    def deployments_state(self) -> dict[str, dict[str, Any]]:
        """`{name: {"replicas", "digest"}}` of every Deployment (stand-integrity preflight)."""
        out: dict[str, dict[str, Any]] = {}
        for d in self.apps.list_namespaced_deployment(
            self.namespace, _request_timeout=K8S_REQUEST_TIMEOUT_S
        ).items:
            template = self.apps.api_client.sanitize_for_serialization(d.spec.template)
            out[d.metadata.name] = {
                "replicas": int(d.spec.replicas or 0),
                "digest": template_digest(template),
            }
        return dict(sorted(out.items()))

    def configmap_value(self, name: str, key: str) -> str | None:
        """One key of a ConfigMap (runner-rw may read `frontend-proxy-config` only)."""
        cm = self.core.read_namespaced_config_map(
            name, self.namespace, _request_timeout=K8S_REQUEST_TIMEOUT_S
        )
        value = (cm.data or {}).get(key)
        return str(value) if value is not None else None

    def env(self, deployment: str) -> dict[str, str | None]:
        d = self.apps.read_namespaced_deployment(
            deployment, self.namespace, _request_timeout=K8S_REQUEST_TIMEOUT_S
        )
        container = d.spec.template.spec.containers[0]
        return {e.name: e.value for e in (container.env or [])}

    def set_env(self, deployment: str, values: dict[str, str | None]) -> int:
        """Set (value) or remove (None) env variables on the first container; returns the new revision.

        Uses a JSON patch that replaces the whole env list: a strategic-merge patch merges `env` by
        name and therefore cannot remove a variable (observed 04.10.2026: EXTRA_LATENCY survived
        the cleanup of the bad_deploy fault).
        """
        d = self.apps.read_namespaced_deployment(
            deployment, self.namespace, _request_timeout=K8S_REQUEST_TIMEOUT_S
        )
        container = d.spec.template.spec.containers[0]
        env = list(container.env or [])
        by_name = {e.name: e for e in env}
        for name, value in values.items():
            if value is None:
                env = [e for e in env if e.name != name]
            elif name in by_name:
                by_name[name].value = value
                by_name[name].value_from = None
            else:
                env.append(client.V1EnvVar(name=name, value=value))
        env_json = [
            {"name": e.name, "value": e.value}
            if e.value is not None
            else {"name": e.name, "valueFrom": client.ApiClient().sanitize_for_serialization(e.value_from)}
            for e in env
        ]
        patch = [{"op": "replace", "path": "/spec/template/spec/containers/0/env", "value": env_json}]
        self.apps.patch_namespaced_deployment(
            deployment, self.namespace, patch, _request_timeout=K8S_REQUEST_TIMEOUT_S
        )
        log.info("deployment_env_patched", deployment=deployment, keys=sorted(values))
        return self.wait_rollout(deployment)

    def rollout_restart(self, deployment: str) -> int:
        """`kubectl rollout restart` equivalent: new ReplicaSet, fresh pods with restart count 0.

        Used after cleanup when the target restarted in place during the incident (OOM kills,
        liveness failures under network delay): kubelet's CrashLoopBackOff delay grows with the
        restart count (up to 300 s) and the stand otherwise misses its health timeout (ADR-018).
        """
        stamp = datetime.now(UTC).isoformat()
        patch = {
            "spec": {"template": {"metadata": {"annotations": {"kubectl.kubernetes.io/restartedAt": stamp}}}}
        }
        self.apps.patch_namespaced_deployment(
            deployment, self.namespace, patch, _request_timeout=K8S_REQUEST_TIMEOUT_S
        )
        log.info("deployment_rollout_restarted", deployment=deployment)
        return self.wait_rollout(deployment)

    def wait_settled(self, deployment: str, timeout_s: int = 300) -> int:
        """Rollout complete AND no terminating pod of the deployment left (label `app=<name>`).

        `wait_rollout` returns as soon as updated == ready == replicas, while the old pods may still
        be terminating and serving (smoke 06.10.2026: three healthy checks, then 10-16 % errors and
        p99 10 s for ~50 s). The health checks start only after this returns."""
        deadline = time.time() + timeout_s
        self.wait_rollout(deployment, timeout_s)
        while time.time() < deadline:
            pods = self.core.list_namespaced_pod(
                self.namespace, label_selector=f"app={deployment}", _request_timeout=K8S_REQUEST_TIMEOUT_S
            ).items
            if not any(p.metadata.deletion_timestamp is not None for p in pods):
                return self.wait_rollout(deployment, max(1, int(deadline - time.time())))
            time.sleep(3)
        raise RolloutError(f"deployment/{deployment} still has terminating pods after {timeout_s}s")

    def wait_rollout(self, deployment: str, timeout_s: int = 300) -> int:
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            d = self.apps.read_namespaced_deployment(
                deployment, self.namespace, _request_timeout=K8S_REQUEST_TIMEOUT_S
            )
            spec_replicas = d.spec.replicas or 0
            st = d.status
            if (
                (st.observed_generation or 0) >= (d.metadata.generation or 0)
                and (st.updated_replicas or 0) == spec_replicas
                and (st.ready_replicas or 0) == spec_replicas
                and (st.replicas or 0) == spec_replicas
            ):
                return int((d.metadata.annotations or {}).get("deployment.kubernetes.io/revision", "0"))
            time.sleep(3)
        raise RolloutError(f"deployment/{deployment} rollout not complete within {timeout_s}s")
