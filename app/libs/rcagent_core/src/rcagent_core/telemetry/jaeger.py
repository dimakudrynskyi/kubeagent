"""Jaeger v2 query API client: services, dependency graph, compact traces.

Jaeger v2 serves `/api/v3/*` (the legacy `/api/services` returns 404) while
`/api/dependencies` is still available. Traces are returned in a compact, LLM-friendly
form: no raw span dumps leave this module.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import requests

from rcagent_core.logging import get_logger

log = get_logger(__name__)


class JaegerError(RuntimeError):
    pass


class JaegerNotFound(JaegerError):  # noqa: N818 - a JaegerError for HTTP 404
    """HTTP 404. Jaeger v2 answers a trace search that matches nothing with 404 "No traces found"."""

    def __init__(self, message: str, body: str = "") -> None:
        super().__init__(message)
        self.body = body


@dataclass(frozen=True)
class Edge:
    parent: str
    child: str
    call_count: int


@dataclass
class DependencyGraph:
    nodes: set[str] = field(default_factory=set)
    edges: list[Edge] = field(default_factory=list)

    def neighbors(self, service: str, hops: int = 1) -> set[str]:
        """Services within `hops` undirected hops of `service` (excluding itself)."""
        frontier = {service}
        seen = {service}
        for _ in range(hops):
            nxt: set[str] = set()
            for e in self.edges:
                if e.parent in frontier and e.child not in seen:
                    nxt.add(e.child)
                if e.child in frontier and e.parent not in seen:
                    nxt.add(e.parent)
            seen |= nxt
            frontier = nxt
        seen.discard(service)
        return seen

    def callers(self, service: str) -> set[str]:
        return {e.parent for e in self.edges if e.child == service}

    def callees(self, service: str) -> set[str]:
        return {e.child for e in self.edges if e.parent == service}


@dataclass
class SpanSummary:
    service: str
    operation: str
    duration_ms: float
    error: bool
    # Optional details (defaults keep the positional constructor backward compatible).
    status_code: str | None = None  # rpc.grpc.status_code / http status code attribute, if present
    status_message: str | None = None  # span status message, else the `exception.message` event
    start_ns: int = 0
    span_id: str = ""
    parent_span_id: str = ""


@dataclass
class TraceSummary:
    trace_id: str
    start: datetime
    duration_ms: float
    root_service: str | None
    spans: list[SpanSummary]
    has_error: bool


class JaegerClient:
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

    def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        last: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                resp = self._session.get(url, params=params, timeout=self.timeout_s)
                if resp.status_code == 404:
                    raise JaegerNotFound(f"{url} -> 404", body=resp.text[:500])
                resp.raise_for_status()
                data: dict[str, Any] = resp.json()
                return data
            except (requests.RequestException, ValueError) as exc:
                last = exc
                log.warning("jaeger_request_failed", url=url, attempt=attempt, error=str(exc))
                if attempt < self.retries:
                    time.sleep(min(2.0 * attempt, 6.0))
        raise JaegerError(str(last))

    def services(self) -> list[str]:
        data = self._get("/api/v3/services")
        return sorted(s for s in data.get("services", []) if not s.startswith("jaeger"))

    def dependencies(self, end: datetime, lookback_s: int = 600) -> DependencyGraph:
        params = {"endTs": int(end.timestamp() * 1000), "lookback": lookback_s * 1000}
        data = self._get("/api/dependencies", params)
        graph = DependencyGraph()
        for item in data.get("data", []) or []:
            edge = Edge(item["parent"], item["child"], int(item.get("callCount", 0)))
            graph.edges.append(edge)
            graph.nodes.update((edge.parent, edge.child))
        return graph

    def traces(
        self,
        service: str,
        end: datetime,
        *,
        lookback_s: int = 600,
        limit: int = 20,
        error_only: bool = False,
        min_duration_ms: float | None = None,
    ) -> list[TraceSummary]:
        params: dict[str, Any] = {
            "query.service_name": service,
            "query.start_time_min": _rfc3339(end.timestamp() - lookback_s),
            "query.start_time_max": _rfc3339(end.timestamp()),
            "query.search_depth": limit,
        }
        if error_only:
            # The v3 HTTP gateway takes the attribute filter as ONE JSON-encoded map; the dotted form
            # `query.attributes.error=true` is silently ignored (verified on the stand 06.10.2026).
            params["query.attributes"] = json.dumps({"error": "true"})
        if min_duration_ms is not None:
            params["query.duration_min"] = f"{min_duration_ms / 1000:.3f}s"
        try:
            data = self._get("/api/v3/traces", params)
        except JaegerNotFound as exc:
            if "No traces found" in exc.body:  # an empty search result, not a missing endpoint
                return []
            raise
        return [t for t in _parse_otlp_traces(data) if not error_only or t.has_error][:limit]


def _rfc3339(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_otlp_traces(data: dict[str, Any]) -> list[TraceSummary]:
    """Flatten the OTLP-JSON (`result.resourceSpans`) answer of /api/v3/traces into summaries."""
    per_trace: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for rs in data.get("result", {}).get("resourceSpans", []) or []:
        service = "unknown"
        for attr in rs.get("resource", {}).get("attributes", []) or []:
            if attr.get("key") == "service.name":
                service = attr.get("value", {}).get("stringValue", service)
        for ss in rs.get("scopeSpans", []) or []:
            for span in ss.get("spans", []) or []:
                per_trace.setdefault(span["traceId"], []).append((service, span))
    out: list[TraceSummary] = []
    for trace_id, spans in per_trace.items():
        summaries: list[SpanSummary] = []
        starts: list[int] = []
        ends: list[int] = []
        root_service: str | None = None
        for service, span in spans:
            s_ns = int(span.get("startTimeUnixNano", 0))
            e_ns = int(span.get("endTimeUnixNano", s_ns))
            starts.append(s_ns)
            ends.append(e_ns)
            status = span.get("status", {}) or {}
            error = status.get("code") in ("STATUS_CODE_ERROR", 2)
            if not span.get("parentSpanId"):
                root_service = service
            summaries.append(
                SpanSummary(
                    service,
                    span.get("name", ""),
                    (e_ns - s_ns) / 1e6,
                    error,
                    status_code=_status_code(span),
                    status_message=_status_message(span),
                    start_ns=s_ns,
                    span_id=str(span.get("spanId", "")),
                    parent_span_id=str(span.get("parentSpanId", "") or ""),
                )
            )
        t0 = min(starts) if starts else 0
        t1 = max(ends) if ends else 0
        out.append(
            TraceSummary(
                trace_id=trace_id,
                start=datetime.fromtimestamp(t0 / 1e9, tz=UTC),
                duration_ms=(t1 - t0) / 1e6,
                root_service=root_service,
                spans=sorted(summaries, key=lambda x: -x.duration_ms),
                has_error=any(s.error for s in summaries),
            )
        )
    return sorted(out, key=lambda t: -t.duration_ms)


_STATUS_CODE_ATTRS = ("rpc.grpc.status_code", "http.response.status_code", "http.status_code")


def _attr_value(value: dict[str, Any]) -> Any:
    """Scalar of an OTLP-JSON AnyValue (`{"stringValue": ...}`, `{"intValue": "14"}`, ...)."""
    for key in ("stringValue", "intValue", "boolValue", "doubleValue"):
        if key in value:
            return value[key]
    return None


def _attrs(items: list[dict[str, Any]] | None) -> dict[str, Any]:
    return {a.get("key", ""): _attr_value(a.get("value", {}) or {}) for a in items or []}


def _status_code(span: dict[str, Any]) -> str | None:
    attrs = _attrs(span.get("attributes"))
    for key in _STATUS_CODE_ATTRS:
        if attrs.get(key) is not None:
            return str(attrs[key])
    return None


def _status_message(span: dict[str, Any]) -> str | None:
    message = (span.get("status", {}) or {}).get("message")
    if message:
        return str(message)
    for event in span.get("events", []) or []:
        if event.get("name") == "exception":
            msg = _attrs(event.get("attributes")).get("exception.message")
            if msg:
                return str(msg)
    return None
