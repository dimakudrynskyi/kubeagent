"""Fault keeper (ADR-007, decision 04.10.2026: option 1).

Chaos Mesh binds StressChaos/NetworkChaos to the containers selected at creation time; a recreated
pod — or a container restarted in place after an OOM kill — is not re-injected, so `restart_pod`
(or the OOM itself) would trivially "cure" CPU, memory and network faults.
The keeper models a root cause that survives a pod restart: while the scenario is active it
watches the target's pods and re-injects the fault into any new pod. Deployment env faults need
no keeper — the misconfiguration lives in the Deployment spec and only a rollback removes it.

Freeze (ADR-023, decision of 06.10.2026: the fault is bound to the pod instance). Before remediation
the keeper keeps the fault alive in any pod of the target, as above. When remediation begins (right
before the runner calls the brain) `freeze()` fixes the target pod set to the pods that exist at that
moment: from then on the keeper re-injects only into those pods when they restart in place (OOM kill,
liveness failure: same pod name, higher restart count), never into pods created afterwards (by the
agent's restart_pod, scale_up or rollback_deployment). The freeze and every ignored new pod are
recorded as keeper events (`IncidentRecord.fault_events`).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from rcagent_core.logging import get_logger

log = get_logger(__name__)


STOP_TIMEOUT_ERROR = "stop: check still running"  # a re-injection hung; the stand may be faulty


class Reinjectable(Protocol):
    def reinject(self, pods: list[str] | None = None) -> str | None: ...


class PodLister(Protocol):
    def pod_signatures(self, service: str) -> set[str]: ...


@dataclass
class KeeperEvent:
    t: datetime
    kind: str  # "pods_changed" | "reinjected" | "frozen" | "skipped" | "error"
    detail: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"t": self.t.isoformat(), "kind": self.kind, **self.detail}


class FaultKeeper:
    """Polls the target's pod set; on change, asks the fault to re-inject itself."""

    def __init__(
        self,
        fault: Reinjectable,
        pods: PodLister,
        target: str,
        *,
        poll_seconds: float = 5.0,
        settle_seconds: float = 5.0,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.fault = fault
        self.pods = pods
        self.target = target
        self.poll_seconds = poll_seconds
        self.settle_seconds = settle_seconds
        self.sleep = sleep
        self.clock = clock or (lambda: datetime.now(UTC))
        self.events: list[KeeperEvent] = []
        self._stop = threading.Event()
        self._armed = threading.Event()
        self._thread: threading.Thread | None = None
        self._known: set[str] = set()
        self._frozen: frozenset[str] | None = None  # pod names the fault stays bound to (ADR-023)
        # Held for a whole check (incl. the settle wait and the re-injection), by `freeze()` and by
        # the final diff of `stop()`: a freeze never interleaves with a re-injection, so a re-injection
        # decided before the freeze completes before the frozen set is taken (and the pod it targets
        # is in that set), and every re-injection after the freeze sees the frozen set.
        self._lock = threading.RLock()

    # -- control --------------------------------------------------------------

    def start(self) -> None:
        """Capture the pre-injection pod signatures and start polling; checks begin after `arm()`.

        The reference must be taken *before* the fault is injected: a memory stress OOM-kills the
        container within seconds, often before the chaos object reports AllInjected, and a keeper
        started afterwards would take the already-restarted container as its baseline (observed
        05.10: no re-injection, fault effectively one-shot).
        """
        self._known = self._safe_pods()
        self._stop.clear()
        self._armed.clear()
        self._thread = threading.Thread(target=self._loop, name=f"keeper-{self.target}", daemon=True)
        self._thread.start()

    def arm(self) -> None:
        """Enable re-injection (call once the fault is injected)."""
        self._armed.set()

    def freeze(self) -> list[str]:
        """Bind the fault to the pods that exist now (call right before remediation, ADR-023).

        Later in-place restarts of these pods are still re-injected (into exactly these pods);
        pods created afterwards are recorded but never re-injected. Returns the frozen pod names.
        Waits for a check in progress; a pod change pending since the last poll is handled by the
        next check under the frozen rule.
        """
        with self._lock:
            names = sorted(_names(self._safe_pods()))
            self._frozen = frozenset(names)
            self.events.append(KeeperEvent(self.clock(), "frozen", {"pods": names}))
        log.info("keeper_frozen", target=self.target, pods=names)
        return names

    @property
    def frozen(self) -> frozenset[str] | None:
        with self._lock:
            return self._frozen

    def stop(self, timeout: float = 30.0) -> None:
        """Stop polling; record (without re-injecting) a pod change that happened since the last poll,
        so restarts just before cleanup still count for the in-place-restart decision (ADR-018)."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        if not self._lock.acquire(timeout=timeout):  # a re-injection still hangs: leave `_known` alone
            self.events.append(KeeperEvent(self.clock(), "error", {"error": STOP_TIMEOUT_ERROR}))
            return
        try:
            current = self._safe_pods()
            if self._armed.is_set() and current != self._known:
                self.events.append(
                    KeeperEvent(
                        self.clock(),
                        "pods_changed",
                        {
                            "new": sorted(current - self._known),
                            "gone": sorted(self._known - current),
                            "final": True,
                        },
                    )
                )
                self._known = current
        finally:
            self._lock.release()

    # -- one iteration (public for tests) -------------------------------------

    def check_once(self) -> bool:
        """Compare the pod set with the last known one; re-inject when new pods appeared.

        After `freeze()` only pod signatures whose pod name is frozen (in-place restarts) lead to a
        re-injection, restricted to those pods; new pod names are recorded as `ignored`. The whole
        check holds the keeper lock (see `__init__`)."""
        with self._lock:
            return self._check_locked()

    def _check_locked(self) -> bool:
        current = self._safe_pods()
        new_pods = current - self._known
        if not new_pods:
            self._known = current
            return False
        frozen = self._frozen
        detail: dict[str, Any] = {"new": sorted(new_pods), "gone": sorted(self._known - current)}
        if frozen is not None:
            detail["frozen"] = True
            detail["ignored"] = sorted(_names(new_pods) - frozen)
        self.events.append(KeeperEvent(self.clock(), "pods_changed", detail))
        log.info("keeper_pods_changed", target=self.target, new=sorted(new_pods), frozen=frozen is not None)
        if not getattr(self.fault, "keeper_managed", True):
            self._known = current  # e.g. bad_deploy: pod changes are recorded (ADR-018), never re-injected
            return True
        if frozen is not None and not (_names(new_pods) & frozen):
            self._known = current  # only pods created after the freeze: the fault does not follow them
            return True
        self.sleep(self.settle_seconds)  # let the new pod become Ready before targeting it
        if self._stop.is_set():  # cleanup began during the settle wait: never re-inject now
            self.events.append(KeeperEvent(self.clock(), "skipped", {"reason": "stopping"}))
            return True
        # Re-read the frozen set right before re-injecting: after a freeze only frozen pod names.
        frozen = self._frozen
        targets = sorted(_names(new_pods) & frozen) if frozen is not None else None
        try:
            name = self.fault.reinject(targets) if targets is not None else self.fault.reinject()
            if name is None:  # nothing was re-created: no "reinjected" event
                self._known = self._safe_pods()
                return True
            reinjected: dict[str, Any] = {"chaos_object": name, "pods": sorted(current)}
            if targets is not None:
                reinjected["bound_to"] = targets
            self.events.append(KeeperEvent(self.clock(), "reinjected", reinjected))
            log.info("keeper_reinjected", target=self.target, chaos_object=name)
        except Exception as exc:
            self.events.append(KeeperEvent(self.clock(), "error", {"error": f"{type(exc).__name__}: {exc}"}))
            log.exception("keeper_reinject_failed", target=self.target)
        self._known = self._safe_pods()
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            if self._armed.is_set():
                self.check_once()
            self._stop.wait(self.poll_seconds)

    def _safe_pods(self) -> set[str]:
        try:
            return self.pods.pod_signatures(self.target)
        except Exception as exc:
            self.events.append(KeeperEvent(self.clock(), "error", {"error": f"{type(exc).__name__}: {exc}"}))
            return self._known


def _names(signatures: set[str]) -> set[str]:
    """Pod names of `<pod>#<restarts>` signatures."""
    return {sig.split("#", 1)[0] for sig in signatures}
