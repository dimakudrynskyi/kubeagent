"""Feature matrix built from a fake Prometheus (no cluster needed)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from rcagent_core.catalog import callee_to_service
from rcagent_core.features import (
    METRICS,
    FeatureMatrixBuilder,
    error_ratio_client_query,
    error_ratio_server_query,
    pod_to_service,
)
from rcagent_core.telemetry.prometheus import Series

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
STEP = 15
ROWS = 5


class FakeProm:
    """Answers query_range by matching substrings of the PromQL expression."""

    def __init__(self) -> None:
        self.grid = [int(T0.timestamp()) + i * STEP for i in range(ROWS)]

    def _series(self, labels: dict[str, str], value: float) -> Series:
        return Series(labels=labels, values=[(float(t), value) for t in self.grid])

    def query_range(self, expr: str, start: datetime, end: datetime, step_s: int) -> list[Series]:
        if "container_cpu_usage_seconds_total" in expr:
            return [
                self._series({"pod": "cartservice-9d7d74676-wl4hr"}, 0.5),
                self._series({"pod": "cartservice-9d7d74676-zzzzz"}, 0.7),  # second replica → mean 0.6
                self._series({"pod": "frontend-54c566867f-9qhnr"}, 0.1),
                self._series({"pod": "unknownthing-abc12-xyz12"}, 9.0),  # not a boutique service → dropped
            ]
        if "kube_pod_container_status_restarts_total" in expr:
            return [self._series({"pod": "cartservice-9d7d74676-wl4hr"}, 2.0)]
        if "container_memory_working_set_bytes" in expr:
            return [self._series({"pod": "redis-cart-bdc55bc8f-4nqg4"}, 200e6)]
        if "histogram_quantile(0.99" in expr and "service_name" in expr:
            return [
                self._series({"service_name": "frontend"}, 300.0),
                self._series(
                    {"service_name": "cartservice"}, 999.0
                ),  # server-side for untraced must be ignored
            ]
        if "histogram_quantile(0.99" in expr and "callee" in expr:
            return [
                self._series({"callee": "hipstershop.CartService"}, 42.0),
                self._series({"callee": "hipstershop.ProductCatalogService"}, 7.0),  # traced → client ignored
            ]
        if "histogram_quantile" in expr:
            return []
        if "STATUS_CODE_ERROR" in expr and "* 60" in expr and "service_name" in expr:
            return [self._series({"service_name": "frontend"}, 12.0)]  # errors per minute
        if "STATUS_CODE_ERROR" in expr and "* 60" in expr and "callee" in expr:
            return [
                self._series({"callee": "hipstershop.CartService"}, 30.0),
                self._series({"callee": "hipstershop.CheckoutService"}, 6.0),  # traced callee → error-client
            ]
        if "STATUS_CODE_ERROR" in expr and "service_name" in expr:
            return [self._series({"service_name": "frontend"}, 0.02)]  # ratio (SLO series)
        if "STATUS_CODE_ERROR" in expr and "callee" in expr:
            return [self._series({"callee": "hipstershop.CartService"}, 0.5)]
        if "traces_span_metrics_calls_total" in expr:
            return [self._series({"service_name": "frontend"}, 12.0)]
        return []


def test_pod_to_service() -> None:
    assert pod_to_service("cartservice-9d7d74676-wl4hr") == "cartservice"
    assert pod_to_service("redis-cart-bdc55bc8f-4nqg4") == "redis-cart"
    assert pod_to_service("notapod") is None


def test_callee_mapping() -> None:
    assert callee_to_service("hipstershop.CartService") == "cartservice"
    assert callee_to_service("hipstershop.AdService/GetAds") == "adservice"
    assert callee_to_service("grpc.health.v1.Health") is None
    assert callee_to_service(None) is None


def test_matrix_layout_and_sources() -> None:
    builder = FeatureMatrixBuilder(FakeProm())  # type: ignore[arg-type]
    df = builder.build(T0, T0 + timedelta(seconds=STEP * (ROWS - 1)), step_s=STEP)

    traced_callees = 6  # all traced services except frontend (no gRPC service name)
    assert df.shape == (ROWS, 1 + 12 * (len(METRICS) + 1) + traced_callees * 3)  # +restarts, +client lat/err
    assert df["cartservice_restarts"].iloc[0] == 2.0 and df["frontend_restarts"].iloc[0] == 0.0
    assert df["checkoutservice_error-client"].iloc[0] == 6.0
    assert df["productcatalogservice_latency-client-99"].iloc[0] == 7.0  # caller-perspective latency
    assert (
        "frontend_latency-client-99" not in df.columns and "cartservice_latency-client-99" not in df.columns
    )
    assert list(df.columns)[:3] == ["time", "frontend_cpu", "frontend_mem"]
    assert df["time"].tolist() == [int(T0.timestamp()) + i * STEP for i in range(ROWS)]

    assert df["cartservice_cpu"].iloc[0] == 0.6  # mean over two replicas
    assert df["frontend_cpu"].iloc[0] == 0.1
    assert df["redis-cart_mem"].iloc[0] == round(200e6 / 2**20, 1)  # MiB, 0.1 precision
    assert df["frontend_latency-99"].iloc[0] == 300.0  # traced → server-side
    assert df["cartservice_latency-99"].iloc[0] == 42.0  # untraced → client-side of callers
    assert df["productcatalogservice_latency-99"].iloc[0] == 0.0  # traced, no server data → filled 0
    assert df["frontend_error"].iloc[0] == 12.0  # errors/min (count), not the ratio
    assert df["cartservice_error"].iloc[0] == 30.0
    assert df["adservice_latency-50"].iloc[0] == 0.0  # no data at all → 0


def test_slo_frame() -> None:
    builder = FeatureMatrixBuilder(FakeProm())  # type: ignore[arg-type]
    slo = builder.build_slo(T0, T0 + timedelta(seconds=STEP * (ROWS - 1)), step_s=STEP)
    assert list(slo.columns) == ["time", "frontend_latency-99", "frontend_error", "frontend_rps"]
    assert slo["frontend_rps"].iloc[-1] == 12.0


def test_error_ratio_queries_are_zero_filled() -> None:
    server = error_ratio_server_query("2m")
    assert server.startswith("(sum by (service_name) (rate(")
    assert 'status_code="STATUS_CODE_ERROR"' in server
    num, den = server.split(" / ")
    assert num.endswith("* 0)") and " or sum by (service_name) (" in num
    assert (
        den
        == 'sum by (service_name) (rate(traces_span_metrics_calls_total{span_kind="SPAN_KIND_SERVER"}[2m]))'
    )
    client = error_ratio_client_query("1m")
    assert " or sum by (callee) (" in client and client.count("label_replace(label_replace(") == 3
    assert "[1m]" in client and "[2m]" not in client
