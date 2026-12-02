"""Actuator and Django clients over httpx.MockTransport; stage store verdict semantics."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from rcagent_brain import actuator_client
from rcagent_brain.actuator_client import ActuatorClient, ActuatorError, ActuatorUnavailable, RollbackRefused
from rcagent_brain.django_client import DjangoClient
from rcagent_brain.stages import StageStore, db_url
from rcagent_brain.testing import T0
from rcagent_core.schemas import ActionRecord, ActionRequest, Decision

REQ = ActionRequest(incident_id="run-1", seq=1, action="scale_up", target="cartservice", params={"delta": 1})


def record(state: str) -> dict[str, Any]:
    return ActionRecord(
        action_id="act-1",
        incident_id="run-1",
        seq=1,
        action="scale_up",
        target="cartservice",
        state=state,  # type: ignore[arg-type]
        t_requested=T0,
    ).model_dump(mode="json")


def client(handler: Any) -> ActuatorClient:
    return ActuatorClient(
        "http://actuator", "tok", transport=httpx.MockTransport(handler), sleep=lambda _s: None, retries=3
    )


def test_error_prefixes_match_the_actuator() -> None:
    import rcagent_actuator  # noqa: PLC0415

    assert actuator_client.ERR_KILL_SWITCH == rcagent_actuator.ERR_KILL_SWITCH
    assert actuator_client.ERR_BEFORE_UNAVAILABLE == rcagent_actuator.ERR_BEFORE_UNAVAILABLE


def test_submit_retries_timeout_then_polls_until_terminal() -> None:
    calls: list[tuple[str, str]] = []
    gets = iter(["executing", "done"])

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        assert req.headers["Authorization"] == "Bearer tok"
        if req.method == "POST":
            if len(calls) == 1:
                raise httpx.ReadTimeout("slow action", request=req)
            assert json.loads(req.content)["seq"] == 1
            return httpx.Response(200, json=record("executing"))
        return httpx.Response(200, json=record(next(gets)))

    rec = client(handler).submit(REQ)
    assert rec.state == "done"
    assert calls == [
        ("POST", "/actions"),
        ("POST", "/actions"),
        ("GET", "/actions/act-1"),
        ("GET", "/actions/act-1"),
    ]


def test_submit_unreachable_and_client_errors() -> None:
    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=req)

    with pytest.raises(ActuatorUnavailable):
        client(down).submit(REQ)
    with pytest.raises(ActuatorError, match="HTTP 401"):
        client(lambda _r: httpx.Response(401, json={"detail": "no"})).submit(REQ)


def test_rollback_409_is_refused() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"detail": "action act-1 (restart_pod) has no undo"})

    with pytest.raises(RollbackRefused, match="no undo"):
        client(handler).rollback("act-1")


def test_django_client_approval_and_events() -> None:
    seen: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen.append({"path": req.url.path, "auth": req.headers.get("Authorization"), **body})
        if req.url.path == "/api/control/approvals":
            return httpx.Response(
                201, json={"id": 5, "expires_at": "2026-10-20T12:10:00Z", "status": "pending"}
            )
        return httpx.Response(202, json={"ok": True})

    dj = DjangoClient("http://django/", "btok", transport=httpx.MockTransport(handler))
    ack = dj.request_approval("run-1", 2, Decision(abstain=True), None)
    dj.event("run-1", "acting", {"seq": 1})
    assert ack is not None and ack["id"] == 5
    assert (
        seen[0]["decision_seq"] == 2 and seen[0]["policy_check"] is None and seen[0]["auth"] == "Bearer btok"
    )
    assert seen[1] == {
        "path": "/api/control/events",
        "auth": "Bearer btok",
        "run_id": "run-1",
        "stage": "acting",
        "detail": {"seq": 1},
    }


def test_django_down_is_best_effort() -> None:
    def down(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=req)

    dj = DjangoClient("http://django", "btok", transport=httpx.MockTransport(down))
    assert dj.request_approval("run-1", 1, Decision(abstain=True), None) is None
    dj.event("run-1", "done", {})  # no exception
    conflict = DjangoClient(
        "http://django", "btok", transport=httpx.MockTransport(lambda _r: httpx.Response(409, json={}))
    )
    assert conflict.request_approval("run-1", 1, Decision(abstain=True), None) is None


def test_first_verdict_wins(tmp_path: Path) -> None:
    store = StageStore(db_url(str(tmp_path / "sub" / "brain.db")))
    v1, created1 = store.put_verdict("run-1", 1, "expired", decided_by="brain", reason="ttl")
    v2, created2 = store.put_verdict("run-1", 1, "approved", decided_by="alice")
    assert created1 and not created2 and v2.verdict == "expired" == v1.verdict
    assert store.get_verdict("run-1", 2) is None and store.ping()
