"""Runner HTTP facade: auth, validation, one run at a time, progress events (fake executor)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from rcagent_core.schemas import IncidentRecord
from rcagent_runner.api import EventSink, Progress, RunBody, RunnerService, create_app
from rcagent_runner.brain_client import FakeBrainClient
from rcagent_runner.incident import run_incident
from rcagent_runner.testing import SCENARIO, Clock, FakeFault, make_deps, result_with

TOKEN = "runner-token"  # noqa: S105
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeExecutor:
    experiment_id = "ui"

    def __init__(self, tmp_path: Path, gate: threading.Event | None = None, fail: bool = False) -> None:
        self.tmp_path = tmp_path
        self.gate = gate
        self.fail = fail
        self.active: list[str] = []
        self.cleanups = 0
        self.bodies: list[RunBody] = []
        self.interrupted: list[str] = []
        self.registry_error = False
        self.lease_holder: str | None = None

    def scenario_ids(self) -> list[str]:
        return [SCENARIO.id]

    def known_llms(self) -> list[str]:
        return ["claude", "gemini", "fake"]

    def preflight(self, body: RunBody) -> dict[str, str]:
        return {}

    def active_faults(self) -> list[str]:
        if self.registry_error:
            raise OSError("results dir not mounted")
        return list(self.active)

    def execute(self, body: RunBody, run_id: str, progress: Progress) -> IncidentRecord:
        self.bodies.append(body)
        if self.gate is not None:
            self.gate.wait(10)
        if self.fail:
            raise RuntimeError("stand unreachable")
        brain = FakeBrainClient(lambda req: result_with(req, []))
        return run_incident(
            SCENARIO,
            FakeFault(),
            make_deps(self.tmp_path, Clock()),
            experiment_id=self.experiment_id,
            configuration=body.configuration,  # type: ignore[arg-type]
            seed=42,
            seq=1,
            llm=body.llm,
            mode=body.mode,
            brain=None if body.configuration == "a" else brain,
            run_id=run_id,
            progress=progress,
        )

    def interrupt(self, run_id: str) -> None:
        self.interrupted.append(run_id)

    def foreign_lease(self) -> str | None:
        return self.lease_holder

    def cleanup(self) -> dict[str, Any]:
        self.cleanups += 1
        return {"undone": [], "chaos_deleted": 0, "active_chaos": []}

    def stand_status(self) -> dict[str, Any]:
        return {"chaos_objects": []}

    def find_record(self, run_id: str) -> Path | None:
        hits = sorted((self.tmp_path / "raw").glob(f"*/{run_id}.json"))
        return hits[0] if hits else None


def client(executor: FakeExecutor, events: EventSink | None = None) -> tuple[TestClient, RunnerService]:
    service = RunnerService(executor, events)  # type: ignore[arg-type]
    return TestClient(create_app(service, TOKEN)), service


def wait_done(service: RunnerService, run_id: str) -> None:
    service.threads[run_id].join(10)


def test_token_is_required(tmp_path: Path) -> None:
    c, _ = client(FakeExecutor(tmp_path))
    assert c.get("/status").status_code == 401
    assert c.get("/status", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.get("/status", headers=AUTH).status_code == 200
    no_token = TestClient(create_app(RunnerService(FakeExecutor(tmp_path)), None))  # type: ignore[arg-type]
    assert no_token.get("/status", headers=AUTH).status_code == 401


def test_validation_like_the_control_plane(tmp_path: Path) -> None:
    c, _ = client(FakeExecutor(tmp_path))
    cases = [
        ({"scenario_id": "nope", "configuration": "a"}, "scenario_id"),
        ({"scenario_id": SCENARIO.id, "configuration": "a", "llm": "claude"}, "llm"),
        ({"scenario_id": SCENARIO.id, "configuration": "g", "mode": "dry-run"}, "mode"),
        ({"scenario_id": SCENARIO.id, "configuration": "v", "llm": "claude", "mode": "auto"}, "mode"),
        ({"scenario_id": SCENARIO.id, "configuration": "b"}, "llm"),
        ({"scenario_id": SCENARIO.id, "configuration": "full", "llm": "gpt"}, "llm"),
    ]
    for body, field in cases:
        r = c.post("/runs", json=body, headers=AUTH)
        assert r.status_code == 422, body
        assert field in r.json()["detail"], body


def test_run_is_started_and_tracked_with_events(tmp_path: Path) -> None:
    posted: list[dict[str, Any]] = []

    def django(r: httpx.Request) -> httpx.Response:
        import json  # noqa: PLC0415

        assert r.url.path == "/api/control/events" and r.headers["authorization"] == f"Bearer {TOKEN}"
        posted.append(json.loads(r.content))
        return httpx.Response(202)

    executor = FakeExecutor(tmp_path)
    sink = EventSink("http://django", TOKEN, transport=httpx.MockTransport(django))
    c, service = client(executor, sink)
    r = c.post(
        "/runs",
        json={"scenario_id": SCENARIO.id, "configuration": "full", "llm": "claude", "mode": "auto"},
        headers=AUTH,
    )
    assert r.status_code == 202, r.text
    run_id = r.json()["run_id"]
    assert r.json()["stage"] == "queued" and run_id.endswith("-cpu_stress-cartservice-full-claude-01")
    wait_done(service, run_id)
    view = c.get(f"/runs/{run_id}", params={"lines": 50}, headers=AUTH).json()
    assert view["stage"] == "record_written" and view["status"] == "completed" and view["done"]
    assert view["record_path"].endswith(f"{run_id}.json")
    assert any(" remediating " in line for line in view["lines"])
    stages = [p["stage"] for p in posted]
    assert stages[0] == "queued" and stages[-1] == "record_written" and "remediating" in stages
    assert all(p["run_id"] == run_id and "t" in p for p in posted)
    assert c.get("/runs/unknown", headers=AUTH).status_code == 404
    # a fresh service (process restart) finds the run by its record on disk
    c2, _ = client(executor)
    assert c2.get(f"/runs/{run_id}", headers=AUTH).json()["status"] == "completed"


def test_one_run_at_a_time_and_active_faults_conflict(tmp_path: Path) -> None:
    gate = threading.Event()
    executor = FakeExecutor(tmp_path, gate=gate)
    c, service = client(executor)
    body = {"scenario_id": SCENARIO.id, "configuration": "a", "llm": None, "mode": "auto"}
    first = c.post("/runs", json=body, headers=AUTH)
    assert first.status_code == 202
    second = c.post("/runs", json=body, headers=AUTH)
    assert second.status_code == 409 and second.json()["run_id"] == first.json()["run_id"]
    assert c.post("/cleanup", headers=AUTH).status_code == 409  # never while a run is active
    assert c.get("/status", headers=AUTH).json()["active_run"] == first.json()["run_id"]
    gate.set()
    wait_done(service, first.json()["run_id"])
    assert c.get("/status", headers=AUTH).json()["active_run"] is None
    executor.active = ["stale-run"]
    third = c.post("/runs", json=body, headers=AUTH)
    assert third.status_code == 409 and third.json()["active_faults"] == ["stale-run"]
    assert c.post("/cleanup", headers=AUTH).status_code == 200 and executor.cleanups == 1


def test_events_are_best_effort_and_a_crashed_run_is_failed(tmp_path: Path) -> None:
    def down(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("django down")

    executor = FakeExecutor(tmp_path, fail=True)
    c, service = client(executor, EventSink("http://django", TOKEN, transport=httpx.MockTransport(down)))
    r = c.post("/runs", json={"scenario_id": SCENARIO.id, "configuration": "a"}, headers=AUTH)
    assert r.status_code == 202
    run_id = r.json()["run_id"]
    wait_done(service, run_id)
    view = c.get(f"/runs/{run_id}", headers=AUTH).json()
    assert view["stage"] == "failed" and "stand unreachable" in view["error"] and view["done"]
    # the lock was released: a new run can start
    executor.fail = False
    deadline = time.monotonic() + 5
    while service.active is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    again = c.post("/runs", json={"scenario_id": SCENARIO.id, "configuration": "a"}, headers=AUTH)
    assert again.status_code == 202
    wait_done(service, again.json()["run_id"])


def test_lock_is_released_on_errors_and_ids_are_validated(tmp_path: Path) -> None:
    executor = FakeExecutor(tmp_path)
    c, service = client(executor)
    body = {"scenario_id": SCENARIO.id, "configuration": "a"}
    executor.registry_error = True
    assert c.post("/runs", json=body, headers=AUTH).status_code == 503
    executor.registry_error = False

    def boom(run_id: str) -> Path | None:
        raise RuntimeError("disk gone")

    executor.find_record = boom  # type: ignore[method-assign]
    import pytest  # noqa: PLC0415

    with pytest.raises(RuntimeError):
        service.start(RunBody(**body))
    assert service.active is None
    del executor.find_record
    r = c.post("/runs", json=body, headers=AUTH)
    assert r.status_code == 202  # the lock was released both times
    wait_done(service, r.json()["run_id"])
    assert c.get("/runs/..%2F..%2Fetc", headers=AUTH).status_code == 404
    assert service.get("../x", 5) is None


def test_two_starts_in_one_second_get_distinct_ids(tmp_path: Path) -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    fixed = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
    service = RunnerService(FakeExecutor(tmp_path), clock=lambda: fixed)  # type: ignore[arg-type]
    first = service.start(RunBody(scenario_id=SCENARIO.id, configuration="a"))[1]["run_id"]
    wait_done(service, first)
    second = service.start(RunBody(scenario_id=SCENARIO.id, configuration="a"))[1]["run_id"]
    wait_done(service, second)
    assert second == f"{first}-2"


def test_shutdown_marks_the_active_run_interrupted(tmp_path: Path) -> None:
    gate = threading.Event()
    executor = FakeExecutor(tmp_path, gate=gate)
    service = RunnerService(executor)  # type: ignore[arg-type]
    with TestClient(create_app(service, TOKEN)) as c:
        run_id = c.post(
            "/runs", json={"scenario_id": SCENARIO.id, "configuration": "a"}, headers=AUTH
        ).json()["run_id"]
    # leaving the context runs the lifespan shutdown (what uvicorn does on SIGTERM)
    assert executor.interrupted == [run_id]
    view = service.get(run_id, 5)
    assert view is not None and view["stage"] == "failed" and "interrupted" in view["error"]
    gate.set()
    wait_done(service, run_id)


def test_runs_and_cleanup_refused_while_another_runner_holds_the_lease(tmp_path: Path) -> None:
    ex = FakeExecutor(tmp_path)
    ex.lease_holder = "server:4242:20261007T100000Z-cpu_stress-cartservice-full-claude-01"
    c, _ = client(ex)
    r = c.post("/runs", json={"scenario_id": SCENARIO.id, "configuration": "a"}, headers=AUTH)
    assert r.status_code == 409
    assert r.json()["lease_holder"] == ex.lease_holder
    assert ex.bodies == []
    r = c.post("/cleanup", headers=AUTH)
    assert r.status_code == 409
    assert ex.cleanups == 0
    ex.lease_holder = None
    assert c.post("/cleanup", headers=AUTH).status_code == 200
