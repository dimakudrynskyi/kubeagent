"""Dependencies of the orchestrator, injected so the loop is unit-tested with fakes.

`BrainDeps` holds everything the orchestrator touches: the stage store, the SLO series source
(`FeatureMatrixBuilder`), a factory of the agent's read-only tool box (scoped per incident), the
dependency edges for the investigation scope, the actuator and Django clients, the LLM adapter
factory, the spend budget, the approval hub and the clocks. `build_deps()` wires the real clients
from the environment (the HTTP service, or the runner calling `orchestrator.remediate` in-process,
which may pass its own Prometheus / Jaeger / Kubernetes clients and actuator client).

Environment read by `build_deps`: `BRAIN_DB` (default `<app>/.dev/brain.db`, absolute, see
`stages.default_db_path`), `ACTUATOR_URL` (default
`http://127.0.0.1:8011`), `ACTUATOR_TOKEN`, `DJANGO_URL` (unset = Django disabled), `BRAIN_TOKEN`
(bearer towards Django), the LLM keys (passed through to `make_adapter`, never logged), and via
`rcagent_core.settings.Settings`: `PROMETHEUS_URL`, `JAEGER_URL`, `INGRESS_USER`,
`INGRESS_PASSWORD`, `KUBECONFIG_BRAIN` (brain-ro), `BOUTIQUE_NAMESPACE`, `CONFIGS_DIR`,
`RESULTS_DIR` (budget ledger in `<RESULTS_DIR>/raw/.budget/`). The SLO series builder uses the
detector's SLO rate window from `<CONFIGS_DIR>/detector.yaml` (`slo_rate_window`).
"""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from rcagent_brain.actuator_client import ActuatorAPI, ActuatorClient
from rcagent_brain.django_client import DjangoAPI, DjangoClient, NullDjango
from rcagent_brain.stages import StageStore, db_url
from rcagent_core.agent.loop import ToolProvider
from rcagent_core.agent.prompts import Prompts, load_prompts
from rcagent_core.agent.tools import StateReader, ToolBox, spanmetrics_edges
from rcagent_core.detector import DetectorConfig
from rcagent_core.features import FeatureMatrixBuilder
from rcagent_core.llm.base import LLMAdapter, LLMsFile, default_llms_path, load_llms, make_adapter
from rcagent_core.llm.budget import Budget
from rcagent_core.logging import get_logger
from rcagent_core.settings import Settings
from rcagent_core.slo import SloSeriesSource
from rcagent_core.telemetry.jaeger import Edge, JaegerClient
from rcagent_core.telemetry.k8s import DeploymentState, K8sReader, PodState
from rcagent_core.telemetry.prometheus import PrometheusClient

log = get_logger(__name__)

DEFAULT_ACTUATOR_URL = "http://127.0.0.1:8011"


def utcnow() -> datetime:
    return datetime.now(UTC)


class Hub(Protocol):
    """Wakes the worker waiting for an approval verdict (`notify` after a verdict is stored)."""

    def wait(self, run_id: str, timeout: float) -> None: ...

    def notify(self, run_id: str) -> None: ...


class ApprovalHub:
    """In-process wake-up of approval waiters. The verdict itself lives in the stage store, so a
    missed notification only delays the waiter until its next poll."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._versions: dict[str, int] = {}

    def wait(self, run_id: str, timeout: float) -> None:
        with self._cond:
            seen = self._versions.get(run_id, 0)
            self._cond.wait_for(lambda: self._versions.get(run_id, 0) != seen, timeout=max(0.0, timeout))

    def notify(self, run_id: str) -> None:
        with self._cond:
            self._versions[run_id] = self._versions.get(run_id, 0) + 1
            self._cond.notify_all()


AdapterFactory = Callable[[str, LLMsFile], LLMAdapter]
ToolboxFactory = Callable[[list[str]], ToolProvider]
EdgesSource = Callable[[datetime], list[Edge]]


@dataclass
class BrainDeps:
    store: StageStore
    slo_source: SloSeriesSource
    toolbox_factory: ToolboxFactory
    edges: EdgesSource
    actuator: ActuatorAPI
    adapter_factory: AdapterFactory
    django: DjangoAPI = field(default_factory=NullDjango)
    budget: Budget | None = None
    llms: LLMsFile | None = None  # used when a request carries no llms snapshot
    prompts: Prompts | None = None  # None = load_prompts() (the current PROMPTS_VERSION)
    hub: Hub = field(default_factory=ApprovalHub)
    clock: Callable[[], datetime] = utcnow  # wall clock: SLO windows, deadlines, approvals
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic  # agent / rules round timing
    approval_poll_seconds: float = 5.0


class LazyK8sReader:
    """`StateReader` building the brain-ro `K8sReader` on first use (the app starts without it)."""

    def __init__(self, kubeconfig: str, namespace: str) -> None:
        self.kubeconfig = kubeconfig
        self.namespace = namespace
        self._reader: K8sReader | None = None
        self._lock = threading.Lock()

    def _r(self) -> K8sReader:
        with self._lock:
            if self._reader is None:
                self._reader = K8sReader(self.kubeconfig, self.namespace)
            return self._reader

    def pods(self, service: str) -> list[PodState]:
        return self._r().pods(service)

    def deployment(self, service: str) -> DeploymentState:
        return self._r().deployment(service)

    def logs(self, service: str, tail_lines: int = 200, container: str | None = None) -> dict[str, str]:
        return self._r().logs(service, tail_lines, container)

    def events(self, service: str, limit: int = 20) -> list[dict[str, Any]]:
        return self._r().events(service, limit)


def slo_rate_window(configs_dir: Path) -> str:
    """`slo.rate_window` of `<configs_dir>/detector.yaml` (the runner and the detector use the same)."""
    return DetectorConfig.load(configs_dir / "detector.yaml").slo.rate_window


def build_deps(
    env: Mapping[str, str] | None = None,
    *,
    settings: Settings | None = None,
    prom: PrometheusClient | None = None,
    jaeger: JaegerClient | None = None,
    k8s: StateReader | None = None,
    actuator: ActuatorAPI | None = None,
    django: DjangoAPI | None = None,
    store: StageStore | None = None,
    budget: Budget | None = None,
) -> BrainDeps:
    """Real dependencies from the environment; any client may be passed in instead (the runner
    reuses its own Prometheus / Jaeger clients and may pass its own actuator client)."""
    env = os.environ if env is None else env
    s = settings or Settings()
    prom = prom or PrometheusClient(s.prometheus_url, auth=s.prometheus_auth, timeout_s=15, retries=6)
    jaeger = jaeger or JaegerClient(s.jaeger_url, auth=s.prometheus_auth)
    reader: StateReader = k8s or LazyK8sReader(str(s.kubeconfig_brain), s.boutique_namespace)
    builder = FeatureMatrixBuilder(prom, namespace=s.boutique_namespace)
    # The SLO checker must read the series the runner's baseline was folded from: the detector's
    # SLO rate window (configs/detector.yaml `slo.rate_window`, 2 m on the stand), not the 1 m default.
    builder.slo_window = slo_rate_window(s.configs_dir)
    llms = load_llms(default_llms_path(s.configs_dir))

    def toolbox(scope: list[str]) -> ToolProvider:
        return ToolBox(prom, jaeger, reader, now=utcnow, scope=scope, namespace=s.boutique_namespace)

    def edges(end: datetime) -> list[Edge]:
        out: list[Edge] = []
        try:
            out.extend(jaeger.dependencies(end).edges)
        except Exception as exc:
            log.warning("edges_jaeger_failed", error=f"{type(exc).__name__}: {exc}")
        try:
            out.extend(spanmetrics_edges(prom, end))
        except Exception as exc:
            log.warning("edges_spanmetrics_failed", error=f"{type(exc).__name__}: {exc}")
        return out

    def adapter(name: str, llms_file: LLMsFile) -> LLMAdapter:
        return make_adapter(name, llms_file, env)

    if actuator is None:
        token = env.get("ACTUATOR_TOKEN") or None
        if token is None:
            log.warning("actuator_token_missing", detail="the actuator will answer 401")
        actuator = ActuatorClient(env.get("ACTUATOR_URL") or DEFAULT_ACTUATOR_URL, token)
    if django is None:
        url = env.get("DJANGO_URL")
        django = DjangoClient(url, env.get("BRAIN_TOKEN") or None) if url else NullDjango()
    return BrainDeps(
        store=store or StageStore(db_url(env.get("BRAIN_DB"), s)),
        slo_source=builder,
        toolbox_factory=toolbox,
        edges=edges,
        actuator=actuator,
        adapter_factory=adapter,
        django=django,
        budget=budget if budget is not None else Budget(caps=llms.caps),
        llms=llms,
        prompts=load_prompts(),
    )
