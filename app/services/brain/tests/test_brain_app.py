"""HTTP layer: auth, approve/reject contract with Django, remediate idempotency and 202, startup resume."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rcagent_brain.app import create_app
from rcagent_brain.deps import ApprovalHub
from rcagent_brain.testing import SimulatedCrash

TOKEN = "brain-test-token"  # noqa: S105
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _crash(_run_id: str, _timeout: float) -> None:
    raise SimulatedCrash("brain process killed while awaiting approval")


def _awaiting(make_world: Any, kit: Any, samples: list[Any] | None = None) -> Any:
    """A world whose run-1 is persisted in `awaiting_approval` (decision 1) after a crash."""
    w = make_world(samples or [kit.FAULTY])
    w.hub.on_wait = _crash
    with pytest.raises(SimulatedCrash):
        w.orchestrator().remediate(kit.request(mode="human-approve"))
    return w


def _wait_until(pred: Any, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > end:
            raise AssertionError("condition not reached")
        time.sleep(0.01)


def test_auth_required(make_world: Any, kit: Any) -> None:
    w = make_world([])
    client = TestClient(create_app(w.orchestrator(), TOKEN, resume_on_startup=False))
    assert client.get("/health").status_code == 200
    assert client.get("/budget").status_code == 401
    assert client.get("/budget", headers={"Authorization": "Bearer wrong"}).status_code == 401
    body = {"decided_by": "a", "reason": "", "decision_seq": 1, "approval_id": 3}
    assert client.post("/incidents/run-1/approve", json=body).status_code == 401
    no_token = TestClient(create_app(w.orchestrator(), None, resume_on_startup=False))
    assert no_token.get("/budget", headers=AUTH).status_code == 401


def test_approve_reject_contract(make_world: Any, kit: Any) -> None:
    w = _awaiting(make_world, kit)
    client = TestClient(create_app(w.orchestrator(), TOKEN, resume_on_startup=False), headers=AUTH)

    def post(verdict: str, seq: int, run_id: str = "run-1") -> Any:
        body = {"decided_by": "alice", "reason": "looks right", "decision_seq": seq, "approval_id": 7}
        return client.post(f"/incidents/{run_id}/{verdict}", json=body)

    status = client.get("/incidents/run-1/status").json()
    assert status["stage"] == "awaiting_approval" and status["result"]["pending"]["decision_seq"] == 1
    assert status["result"]["pending"]["approval_id"] == "7"

    wrong_seq = post("approve", 2)
    assert wrong_seq.status_code == 409 and wrong_seq.json()["awaiting"] is False
    unknown = post("approve", 1, run_id="nope")
    assert unknown.status_code == 409 and unknown.json()["awaiting"] is False

    first = post("approve", 1)
    assert first.status_code == 200 and first.json()["idempotent"] is False
    again = post("approve", 1)
    assert again.status_code == 200 and again.json()["idempotent"] is True
    conflict = post("reject", 1)
    assert conflict.status_code == 409 and "awaiting" not in conflict.json()
    assert client.get("/incidents/missing/status").status_code == 404


def test_expired_approval_answers_not_awaiting(make_world: Any, kit: Any) -> None:
    w = _awaiting(make_world, kit)
    w.clock.advance(601)
    client = TestClient(create_app(w.orchestrator(), TOKEN, resume_on_startup=False), headers=AUTH)
    resp = client.post("/incidents/run-1/approve", json={"decided_by": "a", "decision_seq": 1})
    assert resp.status_code == 409 and resp.json() == {"detail": "approval expired", "awaiting": False}


def test_remediate_returns_result_then_stored_result(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3])
    client = TestClient(create_app(w.orchestrator(), TOKEN, resume_on_startup=False), headers=AUTH)
    body = kit.request().model_dump(mode="json")

    assert client.post("/incidents/other/remediate", json=body).status_code == 422
    first = client.post("/incidents/run-1/remediate", json=body)
    assert first.status_code == 200 and first.json()["outcome"]["recovered"] is True
    again = client.post("/incidents/run-1/remediate", json=body)
    assert again.status_code == 200 and again.json() == first.json()
    assert len(w.actuator.requests) == 1
    assert client.get("/incidents/run-1/status").json()["stage"] == "done"
    other = kit.request(mode="dry-run").model_dump(mode="json")
    assert client.post("/incidents/run-1/remediate", json=other).status_code == 409


def test_http_does_not_take_inprocess_runs(make_world: Any, kit: Any) -> None:
    from rcagent_brain.orchestrator import remediate  # noqa: PLC0415

    w = make_world([kit.FAULTY, kit.FAULTY], crash_after_submit={1})
    deps = w.deps()
    with pytest.raises(SimulatedCrash):
        remediate(kit.request(), deps, store=deps.store)
    orch = w.orchestrator()
    with TestClient(create_app(orch, TOKEN), headers=AUTH) as client:
        assert client.get("/incidents/run-1/status").json()["running"] is False  # not resumed
        resp = client.post("/incidents/run-1/remediate", json=kit.request().model_dump(mode="json"))
        assert resp.status_code == 409 and "inprocess" in resp.json()["detail"]


def test_remediate_duplicate_while_running_is_202(make_world: Any, kit: Any) -> None:
    gate = threading.Event()
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3], gate=gate)
    orch = w.orchestrator()
    client = TestClient(create_app(orch, TOKEN, resume_on_startup=False), headers=AUTH)
    body = kit.request().model_dump(mode="json")
    responses: list[Any] = []
    t = threading.Thread(
        target=lambda: responses.append(client.post("/incidents/run-1/remediate", json=body))
    )
    t.start()
    try:
        _wait_until(lambda: orch.store.get("run-1") is not None and orch.store.get("run-1").stage == "acting")
        dup = client.post("/incidents/run-1/remediate", json=body)
        assert dup.status_code == 202 and dup.json() == {"run_id": "run-1", "stage": "acting"}
        assert client.get("/incidents/run-1/status").json()["running"] is True
    finally:
        gate.set()
        t.join(10)
    assert responses[0].status_code == 200 and responses[0].json()["outcome"]["recovered"] is True


def test_startup_resumes_awaiting_run_and_approval_continues_it(make_world: Any, kit: Any) -> None:
    w = _awaiting(make_world, kit, [kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3])
    w.hub = ApprovalHub()  # real wake-up; the fake clock does not move, so the TTL never expires
    w.script = []  # round 1 is already decided; no further LLM call is needed
    deps = w.deps()
    deps.approval_poll_seconds = 0.05
    from rcagent_brain.orchestrator import Orchestrator  # noqa: PLC0415

    orch = Orchestrator(deps)
    with TestClient(create_app(orch, TOKEN), headers=AUTH) as client:
        _wait_until(lambda: client.get("/incidents/run-1/status").json()["running"])
        resp = client.post("/incidents/run-1/approve", json={"decided_by": "carol", "decision_seq": 1})
        assert resp.status_code == 200
        _wait_until(lambda: client.get("/incidents/run-1/status").json()["stage"] == "done")
        result = client.get("/incidents/run-1/status").json()["result"]
    assert result["outcome"]["recovered"] is True
    assert any("approved by carol" in n for n in result["notes"])


def test_budget_endpoint(make_world: Any, kit: Any, tmp_path: Any) -> None:
    from rcagent_core.llm.base import Caps  # noqa: PLC0415
    from rcagent_core.llm.budget import Budget  # noqa: PLC0415

    w = make_world([])
    w.budget = Budget(tmp_path / "budget", caps=Caps(incident_usd=0.25, daily_usd=10.0))
    w.budget.charge("run-x", 0.5)
    client = TestClient(create_app(w.orchestrator(), TOKEN, resume_on_startup=False), headers=AUTH)
    body = client.get("/budget").json()
    assert body["enabled"] is True and body["spent_today_usd"] >= 0.5
    assert body["caps"] == {"incident_usd": 0.25, "daily_usd": 10.0, "total_usd": None}
    assert body["spent_total_usd"] >= body["spent_today_usd"]
