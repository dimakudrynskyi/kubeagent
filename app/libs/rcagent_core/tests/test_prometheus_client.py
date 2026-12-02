from datetime import UTC, datetime

import pytest
import responses

from rcagent_core.telemetry.prometheus import PrometheusClient, PrometheusError

BASE = "http://prom.test"


@responses.activate
def test_query_range_parses_series_and_nan() -> None:
    responses.get(
        f"{BASE}/api/v1/query_range",
        json={
            "status": "success",
            "data": {
                "resultType": "matrix",
                "result": [
                    {"metric": {"service_name": "frontend"}, "values": [[1.0, "0.5"], [16.0, "NaN"]]},
                ],
            },
        },
    )
    client = PrometheusClient(BASE, auth=("u", "p"), retries=1)
    t = datetime(2026, 10, 20, tzinfo=UTC)
    series = client.query_range("up", t, t, 15)
    assert series[0].labels == {"service_name": "frontend"}
    assert series[0].values[0] == (1.0, 0.5)
    assert series[0].values[1][1] != series[0].values[1][1]  # NaN
    assert responses.calls[0].request.headers["Authorization"].startswith("Basic ")


@responses.activate
def test_error_status_raises() -> None:
    responses.get(f"{BASE}/api/v1/query", json={"status": "error", "errorType": "bad_data", "error": "parse"})
    client = PrometheusClient(BASE, retries=1)
    with pytest.raises(PrometheusError, match="bad_data"):
        client.query("up(")
