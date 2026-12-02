"""Cluster-scoped run lease: at most one runner acts on the stand at a time (across hosts).

Two runners could otherwise act on one cluster — e.g. the compose `runner-api` on the laptop and
a remote `runner matrix` on the server — and `POST /cleanup` (`chaos.cleanup_all()`) of one would
silently remove the fault of the other's incident.

The lease is the ConfigMap `rcagent-run-lease` in the stand namespace (created once by
`infra/manifests/rbac/run-lease-configmap.yaml`, without data — missing keys = a free lease; the RBAC
rule in `infra/manifests/rbac/rbac.yaml` lets runner-rw `get`/`update` that one name only). Its data:

- `holder`     — `<host>:<pid>` of the holding process ("" = free);
- `run_id`     — the run the holder is executing (a matrix updates it per incident; "" between them);
- `holder_id`  — `<host>:<pid>:<run_id>` (for humans and logs);
- `renewed_at` — ISO-8601 UTC of the last renewal; `ttl_s` — validity without renewal (120 s).

`run` / `matrix` / the runner API take the lease before the preflight of an incident and hold it
through the cleanup; a daemon thread renews it every 30 s. A lease not renewed for `ttl_s` is
expired and may be taken over (a crashed holder never blocks the stand for longer than 120 s).
Every write is an optimistic `replace` with the read `resourceVersion`, so two runners racing for a
free lease cannot both win (the loser gets HTTP 409 → `LeaseHeldError`). Clocks of the hosts are
assumed NTP-synchronised (a skew shortens or extends the 120 s validity by the same amount).
"""

from __future__ import annotations

import os
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from kubernetes import client
from kubernetes.client.rest import ApiException

from rcagent_core.logging import get_logger
from rcagent_core.telemetry.k8s import K8S_REQUEST_TIMEOUT_S
from rcagent_runner.chaos import run_label

log = get_logger(__name__)

LEASE_NAME = "rcagent-run-lease"
LEASE_TTL_S = 120
LEASE_RENEW_S = 30


class LeaseError(RuntimeError):
    """The lease cannot be read or written (ConfigMap missing, RBAC, API down)."""


class LeaseHeldError(LeaseError):
    """Another live holder owns the lease."""


class ConfigMapApi(Protocol):
    """The two CoreV1Api calls the lease needs (a fake in tests)."""

    def read_namespaced_config_map(self, name: str, namespace: str, **kwargs: Any) -> Any: ...

    def replace_namespaced_config_map(self, name: str, namespace: str, body: Any, **kwargs: Any) -> Any: ...


@dataclass(frozen=True)
class LeaseState:
    holder: str
    run_id: str
    renewed_at: datetime | None
    ttl_s: int
    resource_version: str | None

    @property
    def holder_id(self) -> str:
        return f"{self.holder}:{self.run_id}"

    def valid(self, now: datetime) -> bool:
        return (
            bool(self.holder)
            and self.renewed_at is not None
            and now - self.renewed_at < timedelta(seconds=self.ttl_s)
        )


def this_holder() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


class RunLease:
    def __init__(
        self,
        core: ConfigMapApi,
        namespace: str,
        *,
        holder: str | None = None,
        ttl_s: int = LEASE_TTL_S,
        renew_s: float = LEASE_RENEW_S,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.core = core
        self.namespace = namespace
        self.holder = holder or this_holder()
        self.ttl_s = ttl_s
        self.renew_s = renew_s
        self.clock = clock
        self.run_id = ""
        self.held = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ read

    def read(self) -> LeaseState:
        try:
            cm = self.core.read_namespaced_config_map(
                LEASE_NAME, self.namespace, _request_timeout=K8S_REQUEST_TIMEOUT_S
            )
        except ApiException as exc:
            if exc.status == 404:
                raise LeaseError(
                    f"ConfigMap {self.namespace}/{LEASE_NAME} is missing: "
                    "kubectl apply -f infra/manifests/rbac/run-lease-configmap.yaml (once)"
                ) from None
            if exc.status == 403:
                raise LeaseError(
                    f"runner-rw may not read ConfigMap {self.namespace}/{LEASE_NAME} (HTTP 403): "
                    "apply infra/manifests/rbac/rbac.yaml (Role rcagent-runner-rw)"
                ) from None
            raise LeaseError(f"lease read failed: HTTP {exc.status} {exc.reason}") from None
        data = cm.data or {}
        renewed: datetime | None = None
        if data.get("renewed_at"):
            try:
                renewed = datetime.fromisoformat(data["renewed_at"])
                if renewed.tzinfo is None:
                    renewed = renewed.replace(tzinfo=UTC)
            except ValueError:
                renewed = None
        return LeaseState(
            holder=data.get("holder", ""),
            run_id=data.get("run_id", ""),
            renewed_at=renewed,
            ttl_s=int(data.get("ttl_s") or self.ttl_s),
            resource_version=getattr(cm.metadata, "resource_version", None),
        )

    def foreign(self) -> LeaseState | None:
        """The lease when another holder owns it and it is still valid; None otherwise."""
        st = self.read()
        if st.holder and st.holder != self.holder and st.valid(self.clock()):
            return st
        return None

    def protected_run_labels(self) -> set[str]:
        """Chaos-object run labels a cleanup must leave alone: the run of a live foreign holder.
        An unreadable lease protects nothing (the caller decides whether to refuse instead)."""
        try:
            st = self.foreign()
        except LeaseError:
            return set()
        return {run_label(st.run_id)} if st is not None and st.run_id else set()

    # ------------------------------------------------------------------ write

    def _write(self, st: LeaseState, holder: str, run_id: str) -> None:
        now = self.clock()
        body = client.V1ConfigMap(
            metadata=client.V1ObjectMeta(
                name=LEASE_NAME,
                resource_version=st.resource_version,
                labels={"app.kubernetes.io/part-of": "rcagent"},
            ),
            data={
                "holder": holder,
                "run_id": run_id,
                "holder_id": f"{holder}:{run_id}" if holder else "",
                "renewed_at": now.isoformat() if holder else "",
                "ttl_s": str(self.ttl_s),
            },
        )
        try:
            self.core.replace_namespaced_config_map(
                LEASE_NAME, self.namespace, body, _request_timeout=K8S_REQUEST_TIMEOUT_S
            )
        except ApiException as exc:
            if exc.status == 409:
                raise LeaseHeldError("lease changed concurrently (another runner took it)") from None
            if exc.status == 403:
                raise LeaseError(
                    f"runner-rw may not update ConfigMap {self.namespace}/{LEASE_NAME} (HTTP 403): "
                    "apply infra/manifests/rbac/rbac.yaml"
                ) from None
            raise LeaseError(f"lease write failed: HTTP {exc.status} {exc.reason}") from None

    def acquire(self, run_id: str = "") -> None:
        """Take (or keep) the lease for `run_id`; `LeaseHeldError` while another holder's is valid.
        Starts the renewal thread on the first acquisition."""
        with self._lock:
            st = self.read()
            now = self.clock()
            if st.holder and st.holder != self.holder and st.valid(now):
                age = (now - st.renewed_at).total_seconds() if st.renewed_at else None
                raise LeaseHeldError(
                    f"run lease held by {st.holder_id} (renewed {age:.0f} s ago, ttl {st.ttl_s} s): "
                    "another runner is acting on this cluster"
                )
            if st.holder and st.holder != self.holder:
                log.warning("run_lease_taken_over", previous=st.holder_id, expired_at=st.renewed_at)
            self._write(st, self.holder, run_id)
            self.run_id = run_id
            self.held = True
        log.info("run_lease_acquired", holder=self.holder, run_id=run_id)
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._renew_loop, name="run-lease", daemon=True)
            self._thread.start()

    def renew(self) -> None:
        with self._lock:
            if not self.held:
                return
            st = self.read()
            if st.holder != self.holder:
                self.held = False
                log.error("run_lease_lost", holder=self.holder, now_held_by=st.holder_id)
                return
            self._write(st, self.holder, self.run_id)

    def release(self) -> None:
        """Stop renewing and free the lease if this process still holds it (best effort)."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        with self._lock:
            if not self.held:
                return
            self.held = False
            try:
                st = self.read()
                if st.holder == self.holder:
                    self._write(st, "", "")
                    log.info("run_lease_released", holder=self.holder)
            except LeaseError as exc:
                log.warning("run_lease_release_failed", error=str(exc))

    def _renew_loop(self) -> None:
        while not self._stop.wait(self.renew_s):
            try:
                self.renew()
            except Exception as exc:  # a failed renewal is retried; the lease expires only after ttl
                log.warning("run_lease_renew_failed", error=f"{type(exc).__name__}: {exc}")
