"""Feature matrix for the detector and the localizer, in the RCAEval/BARO layout.

Columns: `time` (epoch seconds, int) + `{service}_{metric}` for metrics
`cpu`, `mem`, `latency-50`, `latency-90`, `latency-99`, `error` (errors per minute, a count as in
RCAEval) plus `latency-client-50/99` for traced gRPC callees (ADR-014).
BARO's `bocpd` selects columns containing "latency" or "_error"; `robust_scorer` ranks
columns and we fold them to services by prefix (ARCHITECTURE.md §10).

Sources:
- cpu/mem: cAdvisor via kubelet, normalised by container limits (kube-state-metrics);
  pod -> service by stripping the ReplicaSet and pod hashes from the pod name.
- latency/error of traced services: server-side spanmetrics (`span_kind=SPAN_KIND_SERVER`).
- latency/error of untraced services: client-side spanmetrics of their callers; the callee
  is derived from `rpc_service` (Python/Node/C# SDKs) or the `rpc_method` prefix (Go SDK).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable
from datetime import datetime

import pandas as pd

from rcagent_core.catalog import SERVICES, TRACED, ServiceInfo, callee_to_service
from rcagent_core.telemetry.prometheus import PrometheusClient, Series

# Feature-set version recorded in every ranking (ADR-014/015/016): v1 = server-side only, error ratio;
# v2 = + latency-client, error counts, constant-column rule; v3 = + restarts, error-client, mem in MiB.
FEATURES_VERSION = "features-v3"
METRICS: tuple[str, ...] = ("cpu", "mem", "latency-50", "latency-90", "latency-99", "error")
# Caller-perspective latency of a traced callee (client spans of its callers). A network delay on the
# callee's egress is invisible in its own server spans (observed 04.10: productcatalogservice server
# p99 flat at 5 ms while callers saw ~1 s) — the callee would rank last without these columns.
CLIENT_METRICS: tuple[str, ...] = ("latency-client-50", "latency-client-99", "error-client")
# Container restarts per minute (kube-state-metrics): a crash-looping service emits no server spans at
# all, so its own latency/error columns go flat exactly when it is the root cause (observed 05.10:
# mem_stress-checkoutservice detected, target ranked 10th). Restarts are the direct evidence.
RESTART_METRIC = "restarts"
QUANTILES: dict[str, float] = {"latency-50": 0.50, "latency-90": 0.90, "latency-99": 0.99}
CLIENT_QUANTILES: dict[str, float] = {"latency-client-50": 0.50, "latency-client-99": 0.99}
RATE_WINDOW = "1m"

POD_TO_SERVICE_RE = re.compile(r"^(?P<service>.+)-[a-z0-9]+-[a-z0-9]{5}$")


def pod_to_service(pod: str) -> str | None:
    m = POD_TO_SERVICE_RE.match(pod)
    return m.group("service") if m else None


# ---------------------------------------------------------------------------- PromQL


def cpu_query(namespace: str) -> str:
    return (
        f'sum by (pod) (rate(container_cpu_usage_seconds_total{{namespace="{namespace}",'
        f'container!="",container!="POD"}}[{RATE_WINDOW}]))'
        f" / on (pod) group_left () sum by (pod) "
        f'(kube_pod_container_resource_limits{{namespace="{namespace}",resource="cpu"}})'
    )


def mem_query(namespace: str) -> str:
    # Bytes from cAdvisor; the builder converts to MiB rounded to 0.1 (see build()).
    return (
        f'sum by (pod) (container_memory_working_set_bytes{{namespace="{namespace}",'
        f'container!="",container!="POD"}})'
    )


def _bucket_rate(kind: str, window: str = RATE_WINDOW) -> str:
    return f'rate(traces_span_metrics_duration_milliseconds_bucket{{span_kind="SPAN_KIND_{kind}"}}[{window}])'


def _calls_rate(kind: str, extra: str = "", window: str = RATE_WINDOW) -> str:
    return f'rate(traces_span_metrics_calls_total{{span_kind="SPAN_KIND_{kind}"{extra}}}[{window}])'


def _with_callee(expr: str) -> str:
    """Add a `callee` label: from rpc_method prefix (Go), overridden by rpc_service when present."""
    by_method = f'label_replace({expr}, "callee", "$1", "rpc_method", "^([^/]+)/.*")'
    return f'label_replace({by_method}, "callee", "$1", "rpc_service", "(.+)")'


# Public names of the two helpers above (the agent's tools build caller-side queries with them).
calls_rate = _calls_rate
with_callee = _with_callee


def latency_server_query(q: float, window: str = RATE_WINDOW) -> str:
    return f"histogram_quantile({q}, sum by (le, service_name) ({_bucket_rate('SERVER', window)}))"


def latency_client_query(q: float, window: str = RATE_WINDOW) -> str:
    return f"histogram_quantile({q}, sum by (le, callee) ({_with_callee(_bucket_rate('CLIENT', window))}))"


def error_server_query(window: str = RATE_WINDOW) -> str:
    err = _calls_rate("SERVER", ',status_code="STATUS_CODE_ERROR"', window)
    return f"sum by (service_name) ({err}) / sum by (service_name) ({_calls_rate('SERVER', window=window)})"


def error_client_query(window: str = RATE_WINDOW) -> str:
    err = _with_callee(_calls_rate("CLIENT", ',status_code="STATUS_CODE_ERROR"', window))
    return f"sum by (callee) ({err}) / sum by (callee) ({_with_callee(_calls_rate('CLIENT', window=window))})"


def error_ratio_server_query(window: str = RATE_WINDOW) -> str:
    """Error ratio that is 0, not absent, while there are calls but no errors.

    `error_server_query` has no sample at all when the error numerator is empty (no failed span in
    the rate window), so a window summary or forward-fill over it is biased towards the error
    periods. `(err or all * 0) / all` keeps a sample per step whenever there is traffic; with no
    traffic (`all` empty or 0) the result stays absent/NaN.
    """
    err = _calls_rate("SERVER", ',status_code="STATUS_CODE_ERROR"', window)
    total = f"sum by (service_name) ({_calls_rate('SERVER', window=window)})"
    return f"(sum by (service_name) ({err}) or {total} * 0) / {total}"


def error_ratio_client_query(window: str = RATE_WINDOW) -> str:
    """Caller-side error ratio per callee, 0 (not absent) with calls but no errors (see above)."""
    err = _with_callee(_calls_rate("CLIENT", ',status_code="STATUS_CODE_ERROR"', window))
    total = f"sum by (callee) ({_with_callee(_calls_rate('CLIENT', window=window))})"
    return f"(sum by (callee) ({err}) or {total} * 0) / {total}"


def errors_per_minute_server_query(window: str = RATE_WINDOW) -> str:
    """Error *count* per minute (RCAEval `error` columns are counts, not ratios).

    RobustScaler falls back to scale 1 when the healthy IQR is 0, so a ratio in [0, 1] can never
    compete with latency columns in ms (observed 04.10: bad_deploy-frontend with 52 % errors ranked 10th).
    """
    err = _calls_rate("SERVER", ',status_code="STATUS_CODE_ERROR"', window)
    return f"sum by (service_name) ({err}) * 60"


def errors_per_minute_client_query() -> str:
    err = _with_callee(_calls_rate("CLIENT", ',status_code="STATUS_CODE_ERROR"'))
    return f"sum by (callee) ({err}) * 60"


def restarts_per_minute_query(namespace: str) -> str:
    return (
        f"sum by (pod) (increase(kube_pod_container_status_restarts_total"
        f'{{namespace="{namespace}"}}[{RATE_WINDOW}]))'
    )


def rps_server_query(window: str = RATE_WINDOW) -> str:
    return f"sum by (service_name) ({_calls_rate('SERVER', window=window)})"


_DURATION_RE = re.compile(r"^(\d+)([smh])$")
_DURATION_UNIT_S = {"s": 1, "m": 60, "h": 3600}


def window_seconds(window: str) -> int:
    """Seconds of a simple Prometheus range duration ("45s", "2m", "1h")."""
    m = _DURATION_RE.match(window.strip())
    if m is None:
        raise ValueError(f"unsupported range duration {window!r}; expected <int>s|m|h")
    return int(m.group(1)) * _DURATION_UNIT_S[m.group(2)]


def calls_server_query(window: str = RATE_WINDOW) -> str:
    """Calls per `window` of traced services (server spans): request rate x window length (ADR-027).

    Same span kind and grouping as `error_ratio_server_query` / `latency_server_query`, so the count
    is the denominator of exactly the error ratio and p99 the SLO checker judges."""
    return f"{rps_server_query(window)} * {window_seconds(window)}"


def calls_client_query(window: str = RATE_WINDOW) -> str:
    """Calls per `window` of untraced callees, from their callers' client spans (ADR-027); the same
    `callee` derivation as `error_ratio_client_query` / `latency_client_query`."""
    total = f"sum by (callee) ({_with_callee(_calls_rate('CLIENT', window=window))})"
    return f"{total} * {window_seconds(window)}"


# Share of the requests shed by `traffic_limit` at the Envoy edge proxy `frontend-proxy`: Envoy's
# local rate limiter (stat prefix "http_local_rate_limiter") answers them with 429, so they never reach
# `frontend` and are absent from its spans and from the SLO error rate (ADR-005). Denominator: all
# downstream requests of the proxy's HTTP connection manager (stat_prefix "frontend").
# Verified on the stand 2026-10-06 (PodMonitor `frontend-proxy` scrapes /stats/prometheus on the admin
# port 9901): under rps limit 3 and 8 rps of synthetic load the 60 s increase of
# `envoy_http_local_rate_limit_rate_limited` equalled the 4xx class of `envoy_http_downstream_rq_xx`
# (220.8 of 357.6 requests), see results/raw/stand/actions-verify-20261006T141759Z.json.
# `or vector(0)` makes "nothing shed" read 0; when the proxy is not scraped the denominator is empty,
# the result is empty and the shed rate is "not measured".
SHED_RATE_429_QUERY = (
    "(sum(rate(envoy_http_local_rate_limit_rate_limited"
    '{{envoy_local_http_ratelimit_prefix="http_local_rate_limiter"}}[{window}]))'
    " or vector(0))"
    " / sum(rate(envoy_http_downstream_rq_xx"
    '{{envoy_http_conn_manager_prefix="frontend"}}[{window}]))'
)


def shed_rate_429_query(window: str = RATE_WINDOW) -> str:
    return SHED_RATE_429_QUERY.format(window=window)


# ---------------------------------------------------------------------------- builder


def _grid(start: datetime, end: datetime, step_s: int) -> list[int]:
    t0 = int(start.timestamp())
    t1 = int(end.timestamp())
    return list(range(t0, t1 + 1, step_s))


def _snap(ts: float, grid_start: int, step_s: int) -> int:
    return grid_start + round((ts - grid_start) / step_s) * step_s


def index_at(matrix: pd.DataFrame, t: datetime) -> int:
    """Row index of the first grid timestamp >= t (clamped to [1, len-1]) — the scorer's split point."""
    times = matrix["time"].tolist()
    target = int(t.timestamp())
    for i, ts in enumerate(times):
        if ts >= target:
            return max(1, min(i, len(times) - 1))
    return len(times) - 1


class FeatureMatrixBuilder:
    """Builds the `time` + `{service}_{metric}` matrix from Prometheus range queries."""

    def __init__(
        self,
        prom: PrometheusClient,
        namespace: str = "boutique",
        services: Iterable[ServiceInfo] = SERVICES,
    ) -> None:
        self.prom = prom
        self.namespace = namespace
        self.services = tuple(services)
        self.service_names = tuple(s.name for s in self.services)
        self.untraced = frozenset(s.name for s in self.services if not s.traced and s.grpc_service)
        self.traced_callees = frozenset(s.name for s in self.services if s.traced and s.grpc_service)

    # -- helpers ---------------------------------------------------------------

    @staticmethod
    def _traced_by_service_name(labels: dict[str, str]) -> str | None:
        """Server spans: the service itself, only for traced services."""
        name = labels.get("service_name")
        return name if name in TRACED else None

    def _untraced_by_callee(self, labels: dict[str, str]) -> str | None:
        """Client spans of the callers: the callee, only for untraced services."""
        svc = callee_to_service(labels.get("callee"))
        return svc if svc in self.untraced else None

    def _collect(
        self,
        series: list[Series],
        service_of: Callable[[dict[str, str]], str | None],
        grid: list[int],
        step_s: int,
    ) -> dict[str, dict[int, list[float]]]:
        """Group sample values per (service, grid timestamp)."""
        out: dict[str, dict[int, list[float]]] = {}
        g0 = grid[0]
        for s in series:
            service = service_of(s.labels)
            if service is None or service not in self.service_names:
                continue
            bucket = out.setdefault(service, {})
            for ts, val in s.values:
                if math.isnan(val):
                    continue
                bucket.setdefault(_snap(ts, g0, step_s), []).append(val)
        return out

    @staticmethod
    def _column(collected: dict[int, list[float]], grid: list[int]) -> list[float]:
        return [sum(v) / len(v) if (v := collected.get(t)) else math.nan for t in grid]

    def _frame(self, columns: dict[str, list[float]], grid: list[int]) -> pd.DataFrame:
        df = pd.DataFrame({"time": grid, **columns})
        feature_cols = [c for c in df.columns if c != "time"]
        df[feature_cols] = df[feature_cols].ffill().fillna(0.0)
        return df

    # -- public API ------------------------------------------------------------

    def build(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        grid = _grid(start, end, step_s)
        columns: dict[str, list[float]] = {}

        def by_pod(labels: dict[str, str]) -> str | None:
            return pod_to_service(labels.get("pod", ""))

        by_service_name = self._traced_by_service_name
        by_callee = self._untraced_by_callee

        def by_traced_callee(labels: dict[str, str]) -> str | None:
            svc = callee_to_service(labels.get("callee"))
            return svc if svc in self.traced_callees else None

        rq = self.prom.query_range
        cpu = self._collect(rq(cpu_query(self.namespace), start, end, step_s), by_pod, grid, step_s)
        mem = self._collect(rq(mem_query(self.namespace), start, end, step_s), by_pod, grid, step_s)
        latency: dict[str, dict[str, dict[int, list[float]]]] = {}
        for metric, q in QUANTILES.items():
            server = self._collect(
                rq(latency_server_query(q), start, end, step_s), by_service_name, grid, step_s
            )
            client = self._collect(rq(latency_client_query(q), start, end, step_s), by_callee, grid, step_s)
            latency[metric] = {**client, **server}
        client_latency: dict[str, dict[str, dict[int, list[float]]]] = {}
        for metric, q in CLIENT_QUANTILES.items():
            series = rq(latency_client_query(q), start, end, step_s)
            client_latency[metric] = self._collect(series, by_traced_callee, grid, step_s)
        client_latency["error-client"] = self._collect(
            rq(errors_per_minute_client_query(), start, end, step_s), by_traced_callee, grid, step_s
        )
        restarts = self._collect(
            rq(restarts_per_minute_query(self.namespace), start, end, step_s), by_pod, grid, step_s
        )
        err_server = self._collect(
            rq(errors_per_minute_server_query(), start, end, step_s), by_service_name, grid, step_s
        )
        err_client = self._collect(
            rq(errors_per_minute_client_query(), start, end, step_s), by_callee, grid, step_s
        )
        error = {**err_client, **err_server}

        for name in self.service_names:
            columns[f"{name}_cpu"] = self._column(cpu.get(name, {}), grid)
            # MiB rounded to 0.1: raw bytes from cAdvisor are so stable (IQR of a few KB) that a benign
            # 256 KiB fluctuation yields robust z-scores in the hundreds of thousands (observed 05.10:
            # redis-cart_mem scored 262144 and topped the ranking); RCAEval stores memory in MB with
            # limited precision, which is what BARO was tuned on.
            columns[f"{name}_mem"] = [
                round(v / 2**20, 1) if not math.isnan(v) else v for v in self._column(mem.get(name, {}), grid)
            ]
            for metric in QUANTILES:
                columns[f"{name}_{metric}"] = self._column(latency[metric].get(name, {}), grid)
            columns[f"{name}_error"] = self._column(error.get(name, {}), grid)
            columns[f"{name}_{RESTART_METRIC}"] = self._column(restarts.get(name, {}), grid)
            if name in self.traced_callees:
                for metric in CLIENT_METRICS:
                    columns[f"{name}_{metric}"] = self._column(client_latency[metric].get(name, {}), grid)
        return self._frame(columns, grid)

    slo_window: str = RATE_WINDOW  # rate window of the SLO series; longer = smoother p99 at low RPS

    def build_slo(
        self, start: datetime, end: datetime, step_s: int = 15, service: str = "frontend"
    ) -> pd.DataFrame:
        """SLO series of the user-facing service: p99 latency (ms), error rate, requests/s."""
        grid = _grid(start, end, step_s)
        w = self.slo_window

        def by_service_name(labels: dict[str, str]) -> str | None:
            return labels.get("service_name")

        rq = self.prom.query_range
        p99 = self._collect(
            rq(latency_server_query(0.99, w), start, end, step_s), by_service_name, grid, step_s
        )
        err = self._collect(rq(error_server_query(w), start, end, step_s), by_service_name, grid, step_s)
        rps = self._collect(rq(rps_server_query(w), start, end, step_s), by_service_name, grid, step_s)
        return self._frame(
            {
                f"{service}_latency-99": self._column(p99.get(service, {}), grid),
                f"{service}_error": self._column(err.get(service, {}), grid),
                f"{service}_rps": self._column(rps.get(service, {}), grid),
            },
            grid,
        )

    def build_slo_all(self, start: datetime, end: datetime, step_s: int = 15) -> pd.DataFrame:
        """Per-service SLO series for the SLO checker: `{service}_latency-99` (ms), `{service}_error`
        (error ratio, 5xx/gRPC errors over all calls), `{service}_calls` (calls in one SLO rate window =
        request rate x window length; the sparse-service rule of ADR-027 needs it) and `shed_rate_429`
        (edge proxy, see `SHED_RATE_429_QUERY`; NaN = not measured).

        Sources follow the feature matrix: traced services from their server spans, untraced ones
        from the client spans of their callers. All series use the SLO rate window `slo_window`
        (the same as `build_slo`, so frontend is measured exactly as the detector gate and the baseline
        see it). Unlike `build`, gaps are forward-filled but NOT zero-filled: a service without samples
        stays NaN so the checker can tell "no data" from "0"; the same holds for `shed_rate_429`.
        The error ratio is 0.0 while there is traffic without errors (`error_ratio_*_query`) and NaN
        only when there is no traffic at all.
        """
        grid = _grid(start, end, step_s)
        w = self.slo_window
        rq = self.prom.query_range
        by_service_name = self._traced_by_service_name
        by_callee = self._untraced_by_callee

        p99 = {
            **self._collect(rq(latency_client_query(0.99, w), start, end, step_s), by_callee, grid, step_s),
            **self._collect(
                rq(latency_server_query(0.99, w), start, end, step_s), by_service_name, grid, step_s
            ),
        }
        # Zero-filled ratios: with traffic and no errors the column is 0.0, not NaN ("no data").
        err = {
            **self._collect(rq(error_ratio_client_query(w), start, end, step_s), by_callee, grid, step_s),
            **self._collect(
                rq(error_ratio_server_query(w), start, end, step_s), by_service_name, grid, step_s
            ),
        }
        # Calls per SLO window (ADR-027): p99 of ~20 calls is the slowest call and one failure is 5 %.
        calls = {
            **self._collect(rq(calls_client_query(w), start, end, step_s), by_callee, grid, step_s),
            **self._collect(rq(calls_server_query(w), start, end, step_s), by_service_name, grid, step_s),
        }
        shed: dict[int, list[float]] = {}
        for series in rq(shed_rate_429_query(w), start, end, step_s):
            for ts, val in series.values:
                if not math.isnan(val):
                    shed.setdefault(_snap(ts, grid[0], step_s), []).append(val)

        columns: dict[str, list[float]] = {}
        for name in self.service_names:
            columns[f"{name}_latency-99"] = self._column(p99.get(name, {}), grid)
            columns[f"{name}_error"] = self._column(err.get(name, {}), grid)
            columns[f"{name}_calls"] = self._column(calls.get(name, {}), grid)
        df = pd.DataFrame({"time": grid, **columns})
        df[list(columns)] = df[list(columns)].ffill()
        df["shed_rate_429"] = pd.Series(self._column(shed, grid)).ffill()
        return df
