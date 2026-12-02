"""Chaos Mesh custom-resource client (ServiceAccount runner-rw)."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Collection
from pathlib import Path
from typing import Any

from kubernetes import client, config
from kubernetes.client.rest import ApiException

from rcagent_core.logging import get_logger
from rcagent_core.telemetry.k8s import K8S_REQUEST_TIMEOUT_S

log = get_logger(__name__)

GROUP = "chaos-mesh.org"
VERSION = "v1alpha1"
PLURALS = {"StressChaos": "stresschaos", "NetworkChaos": "networkchaos", "PodChaos": "podchaos"}
RUN_LABEL = "rcagent.kpi/run-id"
RUN_ANNOTATION = "rcagent.kpi/run-id"  # the full run id (label values are capped at 63 characters)


def run_label(run_id: str) -> str:
    """Label value of a run's chaos objects: the run id, or (> 63 characters, e.g. a Stage 3 run id
    with configuration and LLM) its first 54 characters + "-" + 8 hex of its sha1 — unique and valid."""
    if len(run_id) <= 63:
        return run_id
    return f"{run_id[:54].rstrip('-_.')}-{hashlib.sha1(run_id.encode()).hexdigest()[:8]}"  # noqa: S324


class ChaosError(RuntimeError):
    pass


class ChaosClient:
    def __init__(self, kubeconfig: Path | str, namespace: str = "boutique") -> None:
        api_client = config.new_client_from_config(config_file=str(kubeconfig))
        api_client.configuration.retries = 5  # transient disconnects (operator ISP) must not fail a step
        self.api = client.CustomObjectsApi(api_client)
        self.namespace = namespace

    def _args(self, kind: str) -> dict[str, str]:
        return {"group": GROUP, "version": VERSION, "namespace": self.namespace, "plural": PLURALS[kind]}

    def create(self, body: dict[str, Any]) -> str:
        kind = body["kind"]
        name: str = body["metadata"]["name"]
        self.api.create_namespaced_custom_object(
            body=body, **self._args(kind), _request_timeout=K8S_REQUEST_TIMEOUT_S
        )
        log.info("chaos_created", kind=kind, name=name)
        return name

    def get(self, kind: str, name: str) -> dict[str, Any]:
        obj: dict[str, Any] = self.api.get_namespaced_custom_object(
            name=name, **self._args(kind), _request_timeout=K8S_REQUEST_TIMEOUT_S
        )
        return obj

    def conditions(self, kind: str, name: str) -> dict[str, str]:
        status = self.get(kind, name).get("status", {})
        return {c["type"]: c["status"] for c in status.get("conditions", [])}

    def wait_injected(self, kind: str, name: str, timeout_s: int = 90) -> dict[str, str]:
        deadline = time.time() + timeout_s
        conds: dict[str, str] = {}
        while time.time() < deadline:
            conds = self.conditions(kind, name)
            if conds.get("AllInjected") == "True":
                return conds
            time.sleep(2)
        raise ChaosError(f"{kind}/{name} not injected within {timeout_s}s: {conds}")

    def delete(self, kind: str, name: str, wait_s: int = 60) -> None:
        try:
            self.api.delete_namespaced_custom_object(
                name=name, **self._args(kind), _request_timeout=K8S_REQUEST_TIMEOUT_S
            )
        except ApiException as exc:
            if exc.status != 404:
                raise
            return
        deadline = time.time() + wait_s
        while time.time() < deadline:
            try:
                self.get(kind, name)
            except ApiException as exc:
                if exc.status == 404:
                    log.info("chaos_deleted", kind=kind, name=name)
                    return
                raise
            time.sleep(2)
        raise ChaosError(f"{kind}/{name} still present after {wait_s}s")

    def list_active(self) -> list[tuple[str, str]]:
        """All chaos objects in the namespace as (kind, name) — the stand must be clean before a run."""
        out: list[tuple[str, str]] = []
        for kind in PLURALS:
            items = self.api.list_namespaced_custom_object(
                **self._args(kind), _request_timeout=K8S_REQUEST_TIMEOUT_S
            ).get("items", [])
            out.extend((kind, it["metadata"]["name"]) for it in items)
        return out

    def list_run(self, run_id: str) -> list[tuple[str, str]]:
        """The chaos objects of one run (every re-injection `-rN` included), by label."""
        out: list[tuple[str, str]] = []
        selector = f"{RUN_LABEL}={run_label(run_id)}"
        for kind in PLURALS:
            items = self.api.list_namespaced_custom_object(
                label_selector=selector, **self._args(kind), _request_timeout=K8S_REQUEST_TIMEOUT_S
            ).get("items", [])
            out.extend((kind, it["metadata"]["name"]) for it in items)
        return out

    def delete_run(self, run_id: str) -> list[tuple[str, str]]:
        """Delete every chaos object of a run (by label, not by name); returns what was deleted."""
        objs = self.list_run(run_id)
        for kind, name in objs:
            self.delete(kind, name)
        return objs

    def cleanup_all(self, keep_run_labels: Collection[str] = ()) -> int:
        """Delete every chaos object in the namespace except those labelled (`RUN_LABEL`) for a run in
        `keep_run_labels` (the run of another runner's live lease, `lease.py`); returns the count."""
        keep = set(keep_run_labels)
        deleted = 0
        for kind in PLURALS:
            items = self.api.list_namespaced_custom_object(
                **self._args(kind), _request_timeout=K8S_REQUEST_TIMEOUT_S
            ).get("items", [])
            for it in items:
                labels = it.get("metadata", {}).get("labels") or {}
                if keep and labels.get(RUN_LABEL) in keep:
                    log.warning("chaos_kept_for_lease_holder", kind=kind, name=it["metadata"]["name"])
                    continue
                self.delete(kind, it["metadata"]["name"])
                deleted += 1
        return deleted

    def container_records(self, kind: str, name: str) -> list[dict[str, Any]]:
        """Which containers the experiment is injected into (status.experiment.containerRecords)."""
        exp = self.get(kind, name).get("status", {}).get("experiment", {})
        records: list[dict[str, Any]] = exp.get("containerRecords", []) or []
        return records
