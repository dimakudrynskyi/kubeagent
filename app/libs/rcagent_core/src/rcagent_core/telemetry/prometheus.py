"""Minimal, typed Prometheus HTTP API client (query and query_range)."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import requests

from rcagent_core.logging import get_logger

log = get_logger(__name__)


class PrometheusError(RuntimeError):
    """Raised when Prometheus is unreachable or answers with an error status."""


@dataclass
class Series:
    labels: dict[str, str]
    values: list[tuple[float, float]] = field(default_factory=list)  # (epoch seconds, value)


def _to_float(raw: str) -> float:
    try:
        return float(raw)
    except ValueError:
        return math.nan


class PrometheusClient:
    def __init__(
        self,
        base_url: str,
        auth: tuple[str, str] | None = None,
        timeout_s: float = 20.0,
        retries: int = 3,
        session: requests.Session | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s
        self.retries = retries
        self._session = session or requests.Session()
        if auth:
            self._session.auth = auth

    # ------------------------------------------------------------------ HTTP

    def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.base_url}/api/v1/{path}"
        last_exc: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = self._session.get(url, params=params, timeout=self.timeout_s)
                if resp.status_code >= 500:
                    raise PrometheusError(f"{url} -> HTTP {resp.status_code}")
                body: dict[str, Any] = resp.json()
                if body.get("status") != "success":
                    raise PrometheusError(f"{url}: {body.get('errorType')}: {body.get('error')}")
                return body
            except (requests.ConnectionError, requests.Timeout, PrometheusError) as exc:
                last_exc = exc
                log.warning("prometheus_request_failed", url=url, attempt=attempt, error=str(exc))
                if attempt < self.retries:
                    time.sleep(min(2.0 * attempt, 10.0))
        raise PrometheusError(str(last_exc))

    # ------------------------------------------------------------------ API

    def query(self, expr: str, at: datetime | None = None) -> list[Series]:
        params: dict[str, Any] = {"query": expr}
        if at is not None:
            params["time"] = at.timestamp()
        body = self._get("query", params)
        result = body["data"]["result"]
        out: list[Series] = []
        for item in result:
            ts, val = item["value"]
            out.append(Series(labels=dict(item["metric"]), values=[(float(ts), _to_float(val))]))
        return out

    def query_range(self, expr: str, start: datetime, end: datetime, step_s: int) -> list[Series]:
        params = {"query": expr, "start": start.timestamp(), "end": end.timestamp(), "step": step_s}
        body = self._get("query_range", params)
        out: list[Series] = []
        for item in body["data"]["result"]:
            values = [(float(ts), _to_float(val)) for ts, val in item["values"]]
            out.append(Series(labels=dict(item["metric"]), values=values))
        return out

    def ready(self) -> bool:
        try:
            resp = self._session.get(f"{self.base_url}/-/ready", timeout=self.timeout_s)
        except requests.RequestException:
            return False
        return resp.status_code == 200
