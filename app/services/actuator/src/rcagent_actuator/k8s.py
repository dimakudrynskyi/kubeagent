"""Kubernetes writes of the actuator (ServiceAccount actuator-rw, namespace boutique).

This module is the only place in the loop that changes the stand. It needs exactly the verbs of the
`rcagent-actuator-rw` Role (infra/manifests/rbac/rbac.yaml): pods get/list/delete, deployments
get (any) and patch (only the Deployments of `rcagent_core.catalog.ACTIONABLE` plus frontend-proxy,
by resourceNames), replicasets list/get, configmap `frontend-proxy-config` get/patch. Scaling patches
`spec.replicas` of the Deployment (no `deployments/scale` subresource), pods are deleted directly
(no `pods/eviction`).

`Writer` is the protocol the actions depend on; `K8sWriter` implements it against the API server,
the tests implement it with an in-memory cluster model.
"""

from __future__ import annotations

import copy
import hashlib
import json
import time
from collections.abc import Callable, Collection
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import urllib3
from kubernetes import client, config
from kubernetes.client.rest import ApiException

from rcagent_core.logging import get_logger

log = get_logger(__name__)

REVISION_ANNOTATION = "deployment.kubernetes.io/revision"
TEMPLATE_HASH_LABEL = "pod-template-hash"
# Pod-template annotation patched by `rollout_restart` (the actuator's own key, so restarts done by
# the actuator are distinguishable from `kubectl rollout restart` and the runner's restarts).
RESTART_ANNOTATION = "rcagent/restartedAt"

RETRIES = 5
# Per-call timeout (seconds) of every Kubernetes API request (`_request_timeout`, connect + read), so a
# hung API server cannot stall an action forever; a timeout is transient and retried by `with_retries`.
# The waits (`wait_ready`, `wait_pods_ready`) keep their own overall deadline on top of it.
K8S_REQUEST_TIMEOUT_S = 30
_T = K8S_REQUEST_TIMEOUT_S
_TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})


class RolloutError(RuntimeError):
    """A Deployment did not become Ready within the timeout."""


class Writer(Protocol):
    """Cluster operations the actions need; implemented by `K8sWriter` and by the test fake.

    `deployment_state(name)` returns a JSON-serialisable dict:

    - `name`, `replicas` (spec), `ready_replicas`, `updated_replicas`, `available_replicas`
    - `revision` (int, annotation `deployment.kubernetes.io/revision`, 0 if absent)
    - `template_hash`: `pod-template-hash` of the ReplicaSet holding the current revision (None if unknown;
      the annotation lags a template patch until the controller syncs, so it is informational)
    - `template_digest`: `template_digest()` of the Deployment's `spec.template` as stored — changes the
      moment a template patch is accepted, independent of the controller
    - `images`: {container: image}; `env`: {container: {var: value}} (valueFrom as a JSON string)
    - `restarted_at`: pod-template annotation `rcagent/restartedAt` (None if never restarted by us)
    - `pods`: sorted names of live pods (not terminating, not in phase Succeeded/Failed);
      `ready_pods`: those of them whose condition Ready is True;
      `terminating`: deletion requested, not finished; `finished`: phase Succeeded or Failed (evicted,
      completed) — such pods never become Ready again and are not counted
    - `replicasets`: [{name, revision, template_hash, template_digest}] owned by the Deployment, sorted
      by revision; an RS `template_digest` equals the Deployment's when the Deployment runs that template
    - `rollout_complete`: observedGeneration ≥ generation and updated = ready = available = replicas
    """

    def deployment_state(self, name: str) -> dict[str, Any]: ...

    def delete_pod(self, name: str) -> None: ...

    def wait_ready(self, deployment: str, timeout_s: int = 300, gone: Collection[str] = ()) -> None: ...

    def wait_pods_ready(
        self, deployment: str, count: int, timeout_s: int = 300, exclude: Collection[str] = ()
    ) -> list[str]: ...

    def scale(self, deployment: str, replicas: int) -> None: ...

    def patch_template_from_replicaset(self, deployment: str, rs_name: str) -> None: ...

    def rollout_restart(self, deployment: str) -> None: ...

    def get_configmap_value(self, name: str, key: str) -> str | None: ...

    def patch_configmap(self, name: str, data: dict[str, str]) -> None: ...


def _transient(exc: Exception) -> bool:
    if isinstance(exc, ApiException):
        return exc.status in _TRANSIENT_STATUS
    return isinstance(exc, urllib3.exceptions.HTTPError | ConnectionError | TimeoutError)


def with_retries[T](fn: Callable[[], T], what: str, retries: int = RETRIES, backoff_s: float = 0.5) -> T:
    """Call `fn`, retrying transient API errors (429/5xx, connection drops) with exponential backoff.

    Every write wrapped here is idempotent (patches set absolute values, a repeated delete of a gone
    pod is treated as success by the caller), so a retry after an ambiguous failure is safe.
    """
    for attempt in range(1, retries + 1):
        try:
            return fn()
        except Exception as exc:
            if attempt == retries or not _transient(exc):
                raise
            delay = backoff_s * 2 ** (attempt - 1)
            log.warning("k8s_retry", what=what, attempt=attempt, delay_s=delay, error=str(exc))
            time.sleep(delay)
    raise AssertionError("unreachable")  # pragma: no cover


def template_digest(template: dict[str, Any]) -> str:
    """Digest of a pod template (API JSON form) without the `pod-template-hash` label, so a Deployment's
    template and the template of the ReplicaSet created from it digest equally."""
    t = copy.deepcopy(template)
    labels = (t.get("metadata") or {}).get("labels") or {}
    labels.pop(TEMPLATE_HASH_LABEL, None)
    return hashlib.sha256(json.dumps(t, sort_keys=True, default=str).encode()).hexdigest()[:16]


_FINISHED_PHASES = frozenset({"Succeeded", "Failed"})


def _pod_ready(pod: Any) -> bool:
    conditions = (pod.status.conditions if pod.status else None) or []
    return any(c.type == "Ready" and c.status == "True" for c in conditions)


def _selector(match_labels: dict[str, str] | None) -> str:
    return ",".join(f"{k}={v}" for k, v in sorted((match_labels or {}).items()))


class K8sWriter:
    def __init__(self, kubeconfig: Path | str, namespace: str = "boutique") -> None:
        cfg = client.Configuration()
        config.load_kube_config(config_file=str(kubeconfig), client_configuration=cfg)
        # urllib3-level retries on dropped connections; must be set before the ApiClient is built
        # (the REST pool reads it once at construction).
        cfg.retries = RETRIES
        api_client = client.ApiClient(cfg)
        self._init(client.CoreV1Api(api_client), client.AppsV1Api(api_client), api_client, namespace)

    @classmethod
    def from_apis(cls, core: Any, apps: Any, api_client: Any, namespace: str = "boutique") -> K8sWriter:
        """Build on given API objects (unit tests with mocked CoreV1Api / AppsV1Api)."""
        self = cls.__new__(cls)
        self._init(core, apps, api_client, namespace)
        return self

    def _init(self, core: Any, apps: Any, api_client: Any, namespace: str) -> None:
        self.core = core
        self.apps = apps
        self.api_client = api_client
        self.namespace = namespace

    def _env_value(self, e: Any) -> str:
        if e.value is not None:
            return str(e.value)
        if e.value_from is not None:
            return json.dumps(self.api_client.sanitize_for_serialization(e.value_from), sort_keys=True)
        return ""

    def _digest(self, template: Any) -> str:
        return template_digest(self.api_client.sanitize_for_serialization(template))

    # ------------------------------------------------------------------ reads

    def _deployment(self, name: str) -> Any:
        return with_retries(
            lambda: self.apps.read_namespaced_deployment(name, self.namespace, _request_timeout=_T),
            f"read deployment/{name}",
        )

    def _pods(self, selector: str) -> list[Any]:
        return list(
            with_retries(
                lambda: (
                    self.core.list_namespaced_pod(
                        self.namespace, label_selector=selector, _request_timeout=_T
                    ).items
                ),
                f"list pods {selector}",
            )
        )

    def _replicasets(self, d: Any) -> list[Any]:
        selector = _selector(d.spec.selector.match_labels)
        items = with_retries(
            lambda: (
                self.apps.list_namespaced_replica_set(
                    self.namespace, label_selector=selector, _request_timeout=_T
                ).items
            ),
            f"list replicasets {selector}",
        )
        uid = d.metadata.uid
        return [rs for rs in items if any(o.uid == uid for o in (rs.metadata.owner_references or []))]

    def deployment_state(self, name: str) -> dict[str, Any]:
        d = self._deployment(name)
        selector = _selector(d.spec.selector.match_labels)
        pods = self._pods(selector)
        finished = [p for p in pods if (p.status.phase if p.status else None) in _FINISHED_PHASES]
        rest = [p for p in pods if p not in finished]
        terminating = [p for p in rest if p.metadata.deletion_timestamp is not None]
        live = [p for p in rest if p.metadata.deletion_timestamp is None]
        revision = int((d.metadata.annotations or {}).get(REVISION_ANNOTATION, "0"))
        rs_list = []
        for rs in self._replicasets(d):
            rs_list.append(
                {
                    "name": rs.metadata.name,
                    "revision": int((rs.metadata.annotations or {}).get(REVISION_ANNOTATION, "0")),
                    "template_hash": (rs.metadata.labels or {}).get(TEMPLATE_HASH_LABEL),
                    "template_digest": self._digest(rs.spec.template),
                }
            )
        rs_list.sort(key=lambda r: (r["revision"], r["name"]))
        current = [r for r in rs_list if r["revision"] == revision]
        containers = d.spec.template.spec.containers
        st = d.status
        replicas = d.spec.replicas if d.spec.replicas is not None else 1
        template_annotations = d.spec.template.metadata.annotations or {}
        return {
            "name": name,
            "replicas": replicas,
            "ready_replicas": st.ready_replicas or 0,
            "updated_replicas": st.updated_replicas or 0,
            "available_replicas": st.available_replicas or 0,
            "revision": revision,
            "template_hash": current[0]["template_hash"] if current else None,
            "template_digest": self._digest(d.spec.template),
            "images": {c.name: c.image for c in containers},
            "env": {c.name: {e.name: self._env_value(e) for e in (c.env or [])} for c in containers},
            "restarted_at": template_annotations.get(RESTART_ANNOTATION),
            "pods": sorted(p.metadata.name for p in live),
            "ready_pods": sorted(p.metadata.name for p in live if _pod_ready(p)),
            "terminating": sorted(p.metadata.name for p in terminating),
            "finished": sorted(p.metadata.name for p in finished),
            "replicasets": rs_list,
            "rollout_complete": (
                (st.observed_generation or 0) >= (d.metadata.generation or 0)
                and (st.updated_replicas or 0) == replicas
                and (st.ready_replicas or 0) == replicas
                and (st.available_replicas or 0) == replicas
                and (st.replicas or 0) == replicas
            ),
        }

    def get_configmap_value(self, name: str, key: str) -> str | None:
        cm = with_retries(
            lambda: self.core.read_namespaced_config_map(name, self.namespace, _request_timeout=_T),
            f"read configmap/{name}",
        )
        value = (cm.data or {}).get(key)
        return None if value is None else str(value)

    # ------------------------------------------------------------------ writes

    def delete_pod(self, name: str) -> None:
        def call() -> None:
            try:
                self.core.delete_namespaced_pod(name, self.namespace, _request_timeout=_T)
            except ApiException as exc:
                if exc.status != 404:  # already gone (e.g. a retried delete): the goal is reached
                    raise

        with_retries(call, f"delete pod/{name}")
        log.info("pod_deleted", pod=name)

    def scale(self, deployment: str, replicas: int) -> None:
        body = {"spec": {"replicas": replicas}}
        with_retries(
            lambda: self.apps.patch_namespaced_deployment(
                deployment, self.namespace, body, _request_timeout=_T
            ),
            f"scale deployment/{deployment}",
        )
        log.info("deployment_scaled", deployment=deployment, replicas=replicas)

    def patch_template_from_replicaset(self, deployment: str, rs_name: str) -> None:
        """`kubectl rollout undo` equivalent: replace the Deployment's pod template with the template
        of ReplicaSet `rs_name`, without its `pod-template-hash` label. The Deployment controller then
        re-adopts that ReplicaSet and gives it a new (highest) revision number.

        A JSON patch replaces the template as a whole; a strategic-merge patch would merge lists by
        name and could not remove an env variable added by the faulty revision.
        """
        rs = with_retries(
            lambda: self.apps.read_namespaced_replica_set(rs_name, self.namespace, _request_timeout=_T),
            f"read replicaset/{rs_name}",
        )
        template = self.api_client.sanitize_for_serialization(rs.spec.template)
        labels = (template.get("metadata") or {}).get("labels") or {}
        labels.pop(TEMPLATE_HASH_LABEL, None)
        patch = [{"op": "replace", "path": "/spec/template", "value": template}]
        with_retries(
            lambda: self.apps.patch_namespaced_deployment(
                deployment, self.namespace, patch, _request_timeout=_T
            ),
            f"patch template deployment/{deployment}",
        )
        log.info("deployment_template_from_replicaset", deployment=deployment, replicaset=rs_name)

    def rollout_restart(self, deployment: str) -> None:
        stamp = datetime.now(UTC).isoformat()
        body = {"spec": {"template": {"metadata": {"annotations": {RESTART_ANNOTATION: stamp}}}}}
        with_retries(
            lambda: self.apps.patch_namespaced_deployment(
                deployment, self.namespace, body, _request_timeout=_T
            ),
            f"rollout restart deployment/{deployment}",
        )
        log.info("deployment_rollout_restarted", deployment=deployment, restarted_at=stamp)

    def patch_configmap(self, name: str, data: dict[str, str]) -> None:
        body = {"data": data}
        with_retries(
            lambda: self.core.patch_namespaced_config_map(name, self.namespace, body, _request_timeout=_T),
            f"patch configmap/{name}",
        )
        log.info("configmap_patched", configmap=name, keys=sorted(data))

    # ------------------------------------------------------------------ waiting

    def wait_ready(self, deployment: str, timeout_s: int = 300, gone: Collection[str] = ()) -> None:
        """Block until the rollout is complete: observedGeneration ≥ generation, updated = ready =
        available = replicas, no pod of the Deployment terminating, none of the pods in `gone` still
        present and exactly `replicas` live pods (so a just-deleted pod cannot be counted as ready).
        Finished pods (Succeeded/Failed, e.g. evicted) are ignored: they are neither live nor pending."""
        deadline = time.monotonic() + timeout_s
        gone_set = set(gone)
        while time.monotonic() < deadline:
            s = self.deployment_state(deployment)
            if (
                s["rollout_complete"]
                and not s["terminating"]
                and not gone_set.intersection(s["pods"])
                and len(s["pods"]) == s["replicas"]
            ):
                return
            time.sleep(2)
        raise RolloutError(f"deployment/{deployment} not Ready within {timeout_s}s")

    def wait_pods_ready(
        self, deployment: str, count: int, timeout_s: int = 300, exclude: Collection[str] = ()
    ) -> list[str]:
        """Block until at least `count` live pods of the Deployment that are not in `exclude` are
        Ready; returns their names. Unlike `wait_ready` it does not require the whole Deployment to
        be Ready: scale_up waits only for the pods it added (ADR-026), so an old pod that stays in
        CrashLoopBackOff (a fault bound to that pod, ADR-023) does not fail the action."""
        deadline = time.monotonic() + timeout_s
        excluded = set(exclude)
        while time.monotonic() < deadline:
            s = self.deployment_state(deployment)
            ready = sorted(set(s["ready_pods"]) - excluded)
            if len(ready) >= count:
                return ready
            time.sleep(2)
        raise RolloutError(f"deployment/{deployment}: {count} new pod(s) not Ready within {timeout_s}s")
