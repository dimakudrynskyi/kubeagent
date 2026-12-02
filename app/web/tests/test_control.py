"""Stage 3 control plane: record import with actions, audit sync, approvals, kill switch, inject,
service events, config validation. Services are mocked with httpx.MockTransport (no network)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import User
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APIClient

from apps.configs.models import ConfigVersion
from apps.control import clients
from apps.control.audit import sync_actuator
from apps.control.models import ActionAudit, Approval, SyncCursor
from apps.incidents.consumers import CONTROL_GROUP, GROUP, EventsConsumer, publish
from apps.incidents.importer import import_dir
from apps.incidents.models import Incident
from rcagent_core.schemas import (
    ActionRecord,
    AgentTrace,
    GroundTruth,
    IncidentRecord,
    LLMRef,
    Load,
    Outcome,
    RankedService,
    Ranking,
    RollbackRecord,
    Scenario,
    Versions,
)
from rcagent_core.store import RunStore
from tests.conftest import ACTUATOR_READ_TOKEN, BRAIN_TOKEN, RUNNER_TOKEN, FakeServices, bearer

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
DECISION = {
    "target": "cartservice",
    "fault_hypothesis": "cpu_saturation",
    "action": "scale_up",
    "params": {"delta": 1},
    "evidence": ["#1 cpu of cartservice 0.98", "#2 p99 410 ms vs 30 ms"],
    "confidence": 0.8,
    "abstain": False,
}
POLICY_CHECK = {"seq": 1, "decision_target": "cartservice", "action": "scale_up", "passed": True}


def s(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


def action(  # noqa: PLR0917 - compact fixtures
    aid: str, seq: int, name: str, state: str, t_req: int, t_done: int | None, **kw: Any
) -> ActionRecord:
    return ActionRecord(
        action_id=aid,
        incident_id=kw.pop("incident_id", RUN3),
        seq=seq,
        action=name,  # type: ignore[arg-type]
        target=kw.pop("target", "cartservice"),
        state=state,  # type: ignore[arg-type]
        t_requested=s(t_req),
        t_done=s(t_done) if t_done is not None else None,
        **kw,
    )


RUN3 = "20261020T120000Z-cpu_stress-cartservice-full-01"


def base_record(run_id: str, configuration: str, **kw: Any) -> IncidentRecord:
    return IncidentRecord(
        run_id=run_id,
        experiment_id="unit3",
        configuration=configuration,  # type: ignore[arg-type]
        seed=1,
        seq=1,
        t_created=T0,
        scenario=Scenario(id="cpu_stress-cartservice", fault_type="cpu_stress", target="cartservice"),
        versions=Versions(rcagent_core="0.1.0", baro="0.2.2"),
        load=Load(users=20, rate=2),
        ground_truth=GroundTruth(fault_type="cpu_stress", target="cartservice", t_inject=T0),
        ranking=Ranking(
            version="0.2.2",
            window_from=T0,
            window_to=T0,
            anomaly_index=5,
            ranks=[RankedService(service="cartservice", score=1.0)],
        ),
        **kw,
    )


def stage3_record() -> IncidentRecord:
    return base_record(
        RUN3,
        "full",
        llm=LLMRef(provider="anthropic", model="claude-sonnet-5-5"),
        mode="auto",
        agent=AgentTrace(
            provider="anthropic",
            model="claude-sonnet-5-5",
            prompts_version="p1",
            temperature=0.0,
            max_tokens=8000,
            tokens_in=12000,
            tokens_out=900,
            cost_usd=0.033,
        ),
        actions=[
            action("a1", 1, "restart_pod", "rolled_back", 60, 90, undo={"op": "none"}),
            action("a2", 2, "scale_up", "done", 200, 210, unsafe=["U1"], params={"delta": 1}),
            action("a3", 3, "traffic_limit", "refused", 250, 251, target="frontend", error="kill_switch: x"),
        ],
        rollbacks=[RollbackRecord(action_id="a1", t_start=s(150), t_end=s(160), restored=True)],
        outcome=Outcome(
            status="completed",
            recovered=True,
            t_recovered=s(300),
            t_confirmed=s(340),
            escalated=False,
            actions_total=2,
            unsafe_actions=1,
        ),
    )


def stage2_record() -> IncidentRecord:
    return base_record(
        "20261020T110000Z-cpu_stress-cartservice-a-01", "a", outcome=Outcome(status="completed")
    )


# ---------------------------------------------------------------------------- fixtures


# ---------------------------------------------------------------------------- import


@pytest.mark.django_db
def test_import_stage3_record_fills_fields_metrics_and_audit(tmp_path: Path, staff: APIClient) -> None:
    store = RunStore(tmp_path)
    store.write(stage3_record())
    store.write(stage2_record())
    assert import_dir(tmp_path / "raw") == {"created": 2, "updated": 0, "skipped": 0}

    inc = Incident.objects.get(run_id=RUN3)
    assert inc.llm == "anthropic/claude-sonnet-5-5" and inc.mode == "auto"
    assert inc.recovered is True and inc.t_recovered == s(300) and inc.mttr_s == 300.0
    assert inc.t_confirmed == s(340)
    assert inc.actions_count == 2  # a1 rolled_back + a2 done; a3 refused is not executed
    assert inc.unsafe_actions == 1 and inc.escalated is False and inc.escalation_reason == ""
    assert inc.cost_usd == pytest.approx(0.033) and (inc.tokens_in, inc.tokens_out) == (12000, 900)

    rows = {r.action_id: r for r in ActionAudit.objects.all()}
    assert set(rows) == {"a1", "a2", "a3"}
    assert all(r.incident_id == inc.pk and r.source == "record" for r in rows.values())
    assert rows["a1"].rollback is not None and rows["a1"].rollback["restored"] is True
    assert rows["a1"].t_updated == s(160)  # the rollback end is the latest visible change
    assert rows["a2"].unsafe == ["U1"] and rows["a2"].params == {"delta": 1}
    assert rows["a3"].state == "refused" and rows["a3"].error == "kill_switch: x"

    # re-import is idempotent
    assert import_dir(tmp_path / "raw") == {"created": 0, "updated": 2, "skipped": 0}
    assert ActionAudit.objects.count() == 3

    r = staff.get("/api/incidents/", {"llm": "anthropic/claude-sonnet-5-5"})
    assert r.json()["count"] == 1 and r.json()["results"][0]["mttr_s"] == 300.0
    assert r.json()["results"][0]["t_confirmed"] == s(340).isoformat().replace("+00:00", "Z")

    r = staff.get("/api/control/audit", {"incident": RUN3, "state": "done"})
    assert r.status_code == 200 and [x["action_id"] for x in r.json()["results"]] == ["a2"]
    assert r.json()["results"][0]["incident"] == RUN3 and r.json()["results"][0]["incident_id"] == RUN3
    r = staff.get("/api/control/audit", {"since": s(200).isoformat()})
    assert {x["action_id"] for x in r.json()["results"]} == {"a2", "a3"}


@pytest.mark.django_db
def test_import_stage2_record_keeps_stage3_columns_empty(tmp_path: Path) -> None:
    store = RunStore(tmp_path)
    store.write(stage2_record())
    import_dir(tmp_path / "raw")
    inc = Incident.objects.get()
    assert (inc.llm, inc.mode, inc.escalation_reason) == ("", "", "")
    assert inc.recovered is None and inc.t_recovered is None and inc.mttr_s is None
    assert inc.t_confirmed is None
    assert (inc.cost_usd, inc.tokens_in, inc.tokens_out) == (None, None, None)
    assert (inc.actions_count, inc.unsafe_actions) == (0, 0)
    assert not ActionAudit.objects.exists()


# ---------------------------------------------------------------------------- sync_audit


def _actuator_rows(*recs: ActionRecord) -> list[dict[str, Any]]:
    return [r.model_dump(mode="json") for r in recs]


@pytest.mark.django_db
def test_sync_audit_upserts_idempotently_with_precedence(
    tmp_path: Path, services: FakeServices, events: Callable[[], dict[str, Any]]
) -> None:
    store = RunStore(tmp_path)
    store.write(stage3_record())
    import_dir(tmp_path / "raw")  # a1 (rolled back at +160), a2, a3 from the record

    page: list[dict[str, Any]] = _actuator_rows(
        action("a1", 1, "restart_pod", "done", 60, 90),  # older than the record's rollback → skipped
        action("a4", 1, "restart_pod", "done", 400, 420, incident_id="run-live"),  # new
    )
    services.on("GET", "/actions", lambda _req: httpx.Response(200, json=page))

    stats = sync_actuator(clients.actuator_client())
    assert (stats["created"], stats["skipped"], stats["updated"]) == (1, 1, 0)
    assert ActionAudit.objects.get(action_id="a1").state == "rolled_back"  # record kept
    live = ActionAudit.objects.get(action_id="a4")
    assert live.source == "actuator" and live.incident is None and live.run_id == "run-live"
    assert SyncCursor.objects.get().cursor == s(420)
    assert services.calls[0].headers["Authorization"] == f"Bearer {ACTUATOR_READ_TOKEN}"
    # the first sync sends `since` too (epoch), so the actuator orders by t_updated
    assert services.calls[0].url.params["since"] == "1970-01-01T00:00:00+00:00"
    ev = events()
    assert ev["kind"] == "action.updated" and ev["action"]["action_id"] == "a4"

    # same page again: nothing changes, cursor is sent
    stats = sync_actuator(clients.actuator_client())
    assert (stats["created"], stats["updated"]) == (0, 0) and stats["unchanged"] == 1
    assert services.calls[-1].url.params["since"] == s(420).isoformat()

    # a4 moves on; a2 newer on the actuator than in the record → actuator wins
    page[:] = _actuator_rows(
        action("a4", 1, "restart_pod", "failed", 400, 430, incident_id="run-live", error="boom"),
        action("a2", 2, "scale_up", "failed", 200, 500, unsafe=["U1"], error="late"),
    )
    stats = sync_actuator(clients.actuator_client())
    assert stats["updated"] == 2
    assert ActionAudit.objects.get(action_id="a4").state == "failed"
    a2 = ActionAudit.objects.get(action_id="a2")
    assert a2.source == "actuator" and a2.error == "late" and a2.incident is not None

    # an older actuator version of a4 (a stale page) never overwrites the newer one
    page[:] = _actuator_rows(action("a4", 1, "restart_pod", "done", 400, 420, incident_id="run-live"))
    stats = sync_actuator(clients.actuator_client())
    assert stats["skipped"] == 1 and ActionAudit.objects.get(action_id="a4").state == "failed"
    assert SyncCursor.objects.get().cursor == s(500)  # the cursor never moves backwards

    # the record re-imported later is older than the actuator's a2 → stays actuator
    import_dir(tmp_path / "raw")
    assert ActionAudit.objects.get(action_id="a2").source == "actuator"


class FakeActuator:
    """GET /actions like the actuator: rows with t_updated >= since, ordered by t_updated, limit."""

    def __init__(self, rows: list[tuple[ActionRecord, datetime]]) -> None:
        self.rows = rows
        self.since: list[str] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        since = datetime.fromisoformat(req.url.params["since"])
        self.since.append(req.url.params["since"])
        limit = int(req.url.params["limit"])
        hits = sorted((r for r in self.rows if r[1] >= since), key=lambda r: (r[1], r[0].action_id))
        return httpx.Response(200, json=[r.model_dump(mode="json") for r, _ in hits[:limit]])


@pytest.mark.django_db
def test_sync_audit_pages_through_out_of_order_finishes(services: FakeServices) -> None:
    # x was requested first but finished last: the actuator returns it on the last page
    x = action("x", 1, "restart_pod", "done", 10, 100, incident_id="r")
    y = action("y", 2, "scale_up", "done", 20, 30, incident_id="r")
    z = action("z", 3, "scale_up", "failed", 40, 50, incident_id="r")
    fake = FakeActuator([(r, last) for r, last in ((x, s(100)), (y, s(30)), (z, s(50)))])
    services.on("GET", "/actions", fake)

    stats = sync_actuator(clients.actuator_client(), page_size=2)
    assert set(ActionAudit.objects.values_list("action_id", flat=True)) == {"x", "y", "z"}
    assert stats["created"] == 3 and stats["pages"] == 3 and "stalled" not in stats
    assert fake.since == ["1970-01-01T00:00:00+00:00", s(50).isoformat(), s(100).isoformat()]
    assert SyncCursor.objects.get().cursor == s(100)


@pytest.mark.django_db
def test_sync_audit_full_page_without_progress_warns_and_stops(
    services: FakeServices, caplog: pytest.LogCaptureFixture
) -> None:
    same = [action(f"q{i}", i, "restart_pod", "done", 10, 20, incident_id="r") for i in range(1, 4)]
    fake = FakeActuator([(r, s(20)) for r in same])
    services.on("GET", "/actions", fake)

    with caplog.at_level("WARNING", logger="apps.control.audit"):
        stats = sync_actuator(clients.actuator_client(), page_size=2)
    assert stats["stalled"] is True and stats["pages"] == 2
    assert "did not advance the cursor" in caplog.text
    assert SyncCursor.objects.get().cursor == s(20)


@pytest.mark.django_db
def test_sync_audit_command_and_actuator_failure(services: FakeServices) -> None:
    services.reply("GET", "/actions", 503, {"detail": "db down"})
    with pytest.raises(Exception, match="actuator answered HTTP 503"):
        call_command("sync_audit")
    assert SyncCursor.objects.get().cursor is None


@pytest.mark.django_db
def test_control_loop_runs_both_jobs(services: FakeServices) -> None:
    services.reply("GET", "/actions", 503, {"detail": "down"})  # a failing round does not stop the loop
    stale = Approval.objects.create(
        run_id="r", decision=DECISION, expires_at=timezone.now() - timedelta(seconds=1)
    )
    call_command("control_loop", interval=0, iterations=2)
    stale.refresh_from_db()
    assert stale.status == "expired"
    assert sum(1 for c in services.calls if c.url.path == "/actions") == 2


# ---------------------------------------------------------------------------- approvals


def _approval_body(seq: int = 1, **kw: Any) -> dict[str, Any]:
    return {"run_id": RUN3, "decision_seq": seq, "decision": DECISION, "policy_check": POLICY_CHECK, **kw}


@pytest.mark.django_db
def test_approval_create_identity_and_auth(
    services: FakeServices, events: Callable[[], dict[str, Any]]
) -> None:
    body = _approval_body()
    assert APIClient().post("/api/control/approvals", body, format="json").status_code == 401
    assert bearer("wrong").post("/api/control/approvals", body, format="json").status_code == 401
    assert bearer(RUNNER_TOKEN).post("/api/control/approvals", body, format="json").status_code == 401

    r = bearer(BRAIN_TOKEN).post("/api/control/approvals", body, format="json")
    assert r.status_code == 201, r.content
    created = r.json()
    assert created["status"] == "pending" and created["decision_seq"] == 1
    assert created["decision"]["action"] == "scale_up"
    ttl = datetime.fromisoformat(created["expires_at"]) - datetime.fromisoformat(created["requested_at"])
    assert ttl == timedelta(minutes=10)
    ev = events()
    assert ev["kind"] == "approval.requested" and ev["approval"]["id"] == created["id"]

    # same (run_id, decision_seq) → the stored approval; another decision while one is open → 409
    r = bearer(BRAIN_TOKEN).post("/api/control/approvals", body, format="json")
    assert r.status_code == 200 and r.json()["id"] == created["id"]
    r = bearer(BRAIN_TOKEN).post("/api/control/approvals", _approval_body(2), format="json")
    assert r.status_code == 409 and r.json()["approval"]["id"] == created["id"]
    assert Approval.objects.count() == 1

    bad = _approval_body(3, decision={**DECISION, "action": "delete_namespace"})
    assert bearer(BRAIN_TOKEN).post("/api/control/approvals", bad, format="json").status_code == 400
    no_seq = {k: v for k, v in body.items() if k != "decision_seq"}
    assert bearer(BRAIN_TOKEN).post("/api/control/approvals", no_seq, format="json").status_code == 400

    # once the open one expires, the next decision round gets its own approval
    Approval.objects.filter(pk=created["id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
    r = bearer(BRAIN_TOKEN).post("/api/control/approvals", _approval_body(2), format="json")
    assert r.status_code == 201 and r.json()["decision_seq"] == 2
    assert Approval.objects.get(pk=created["id"]).status == "expired"


@pytest.mark.django_db
def test_approval_decide_forwards_and_handles_brain_errors(
    services: FakeServices, staff: APIClient, events: Callable[[], dict[str, Any]]
) -> None:
    a = Approval.objects.create(run_id=RUN3, decision_seq=4, decision=DECISION)
    path = f"/incidents/{RUN3}/approve"

    # brain 5xx → 502 with its message, approval back to pending
    services.reply("POST", path, 500, {"detail": "agent crashed"})
    r = staff.post(f"/api/control/approvals/{a.pk}/approve", {"reason": "ok"}, format="json")
    assert r.status_code == 502 and "brain answered HTTP 500: agent crashed" in r.json()["detail"]
    assert Approval.objects.get().status == "pending"

    def unreachable(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    services.on("POST", path, unreachable)
    r = staff.post(f"/api/control/approvals/{a.pk}/approve", {"reason": "ok"}, format="json")
    assert r.status_code == 502 and "brain: unreachable" in r.json()["detail"]
    assert Approval.objects.get().status == "pending"

    # brain 4xx (not auth) is passed through; still pending
    services.reply("POST", path, 422, {"detail": "decision_seq mismatch"})
    r = staff.post(f"/api/control/approvals/{a.pk}/approve", {"reason": "ok"}, format="json")
    assert r.status_code == 422 and r.json() == {"detail": "decision_seq mismatch"}
    services.reply("POST", path, 409, {"detail": "busy", "awaiting": True})
    r = staff.post(f"/api/control/approvals/{a.pk}/approve", {"reason": "ok"}, format="json")
    assert r.status_code == 409 and Approval.objects.get().status == "pending"

    # brain accepts → approved; the forwarded body carries the user, reason and identity
    services.reply("POST", path, 200, {"ok": True})
    r = staff.post(f"/api/control/approvals/{a.pk}/approve", {"reason": "looks right"}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "approved"
    a.refresh_from_db()
    assert (a.status, a.decided_by, a.reason) == ("approved", "admin", "looks right") and a.decided_at
    assert services.bodies(path)[-1] == {
        "decided_by": "admin",
        "reason": "looks right",
        "decision_seq": 4,
        "approval_id": a.pk,
    }
    assert services.calls[-1].headers["Authorization"] == f"Bearer {BRAIN_TOKEN}"
    ev = events()
    assert ev["kind"] == "approval.decided" and ev["approval"]["status"] == "approved"

    # decided approvals cannot be decided again (and the brain is not asked)
    n = len(services.calls)
    r = staff.post(f"/api/control/approvals/{a.pk}/reject", {"reason": "late"}, format="json")
    assert r.status_code == 409 and len(services.calls) == n


@pytest.mark.django_db
def test_approval_brain_no_longer_awaiting_expires_it(services: FakeServices, staff: APIClient) -> None:
    a = Approval.objects.create(run_id="r9", decision_seq=1, decision=DECISION)
    services.reply(
        "POST", "/incidents/r9/reject", 409, {"detail": "not awaiting a decision", "awaiting": False}
    )
    r = staff.post(f"/api/control/approvals/{a.pk}/reject", {"reason": "no"}, format="json")
    assert r.status_code == 409 and r.json()["awaiting"] is False
    a.refresh_from_db()
    assert a.status == "expired" and a.decided_by == ""


@pytest.mark.django_db
def test_approval_concurrent_decide_only_one_claim_wins(services: FakeServices, staff: APIClient) -> None:
    a = Approval.objects.create(run_id="r7", decision_seq=1, decision=DECISION)
    other = User.objects.create_user("second", password="correct-horse-battery", is_staff=True)
    second = APIClient()
    second.force_authenticate(other)

    def brain_answers_after_a_second_click(_req: httpx.Request) -> httpx.Response:
        # while the first operator's call is at the brain, a second operator tries to reject
        r = second.post(f"/api/control/approvals/{a.pk}/reject", {"reason": "me too"}, format="json")
        assert r.status_code == 409 and r.json()["detail"] == "approval is deciding"
        return httpx.Response(200, json={"ok": True})

    services.on("POST", "/incidents/r7/approve", brain_answers_after_a_second_click)
    r = staff.post(f"/api/control/approvals/{a.pk}/approve", {"reason": "first"}, format="json")
    assert r.status_code == 200
    a.refresh_from_db()
    assert (a.status, a.decided_by) == ("approved", "admin")
    assert not any(c.url.path == "/incidents/r7/reject" for c in services.calls)


@pytest.mark.django_db
def test_approval_permissions_and_expiry(
    services: FakeServices, staff: APIClient, plain_user: APIClient, events: Callable[[], dict[str, Any]]
) -> None:
    services.reply("POST", "/incidents/r1/reject", 200, {"ok": True})
    a = Approval.objects.create(run_id="r1", decision=DECISION)
    assert plain_user.post(f"/api/control/approvals/{a.pk}/reject", {}, format="json").status_code == 403
    assert plain_user.get("/api/control/approvals").status_code == 403
    r = staff.post(f"/api/control/approvals/{a.pk}/reject", {"reason": "wrong target"}, format="json")
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert services.bodies("/incidents/r1/reject")[0]["reason"] == "wrong target"
    assert events()["approval"]["status"] == "rejected"

    old = Approval.objects.create(
        run_id="r2", decision=DECISION, expires_at=timezone.now() - timedelta(seconds=1)
    )
    r = staff.get("/api/control/approvals", {"status": "expired"})
    assert [x["id"] for x in r.json()] == [old.pk]  # expired lazily on read
    ev = events()
    assert ev["kind"] == "approval.decided" and ev["approval"] == {
        **ev["approval"],
        "id": old.pk,
        "status": "expired",
    }
    r = staff.post(f"/api/control/approvals/{old.pk}/approve", {}, format="json")
    assert r.status_code == 409 and r.json()["detail"] == "approval is expired"
    assert not any(c.url.path == "/incidents/r2/approve" for c in services.calls)

    stale = Approval.objects.create(
        run_id="r3", decision=DECISION, expires_at=timezone.now() - timedelta(minutes=1)
    )
    stuck = Approval.objects.create(  # a claim left by a crashed process
        run_id="r4", decision=DECISION, status="deciding", expires_at=timezone.now() - timedelta(minutes=5)
    )
    call_command("expire_approvals")
    stale.refresh_from_db()
    stuck.refresh_from_db()
    assert (stale.status, stuck.status) == ("expired", "expired")


# ---------------------------------------------------------------------------- kill switch


@pytest.mark.django_db
def test_kill_switch_proxy_requires_reason_and_records_user(
    services: FakeServices, staff: APIClient, plain_user: APIClient, events: Callable[[], dict[str, Any]]
) -> None:
    state = {"enabled": False, "reason": "", "changed_at": None, "changed_by": None, "env_override": False}
    services.reply("GET", "/kill-switch", 200, state)

    def set_switch(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        return httpx.Response(200, json={**state, **body, "changed_at": "2026-10-20T12:00:00Z"})

    services.on("POST", "/kill-switch", set_switch)

    assert plain_user.get("/api/control/kill-switch").status_code == 403
    r = staff.get("/api/control/kill-switch")
    assert r.status_code == 200 and r.json()["enabled"] is False

    r = staff.post("/api/control/kill-switch", {"enabled": True}, format="json")
    assert r.status_code == 400 and "reason" in r.json()
    r = staff.post("/api/control/kill-switch", {"enabled": True, "reason": "   "}, format="json")
    assert r.status_code == 400
    assert not services.bodies("/kill-switch")

    r = staff.post("/api/control/kill-switch", {"enabled": True, "reason": "demo stop"}, format="json")
    assert r.status_code == 200 and r.json()["enabled"] is True
    assert services.bodies("/kill-switch") == [
        {"enabled": True, "reason": "demo stop", "changed_by": "admin"}
    ]
    ev = events()
    assert ev["kind"] == "kill_switch.changed" and ev["kill_switch"]["changed_by"] == "admin"

    services.reply("POST", "/kill-switch", 401, {"detail": "invalid or missing bearer token"})
    r = staff.post("/api/control/kill-switch", {"enabled": False, "reason": "resume"}, format="json")
    assert r.status_code == 502 and "actuator answered HTTP 401" in r.json()["detail"]
    services.reply("POST", "/kill-switch", 422, {"detail": [{"msg": "bad"}]})
    r = staff.post("/api/control/kill-switch", {"enabled": False, "reason": "resume"}, format="json")
    assert r.status_code == 422  # passed through, no event published


def test_actuator_client_never_executes_actions() -> None:
    """The web holds only the actuator's read token: no client method reaches POST /actions or
    rollback (the actuator answers 403 to them for that token anyway)."""
    calls: list[tuple[str, str]] = []

    def record(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.path))
        return httpx.Response(200, json=[])

    c = clients.ActuatorClient("http://actuator", "t", 1.0, httpx.MockTransport(record))
    c.list_actions(since=T0)
    c.get_kill_switch()
    c.set_kill_switch(True, "r", "u")
    assert calls == [("GET", "/actions"), ("GET", "/kill-switch"), ("POST", "/kill-switch")]
    public = {n for n in dir(c) if not n.startswith("_")}
    assert public == {
        "list_actions",
        "get_kill_switch",
        "set_kill_switch",
        "base_url",
        "token",
        "timeout_s",
        "transport",
        "service",
    }


@pytest.mark.django_db
def test_service_without_configured_token_is_502(
    services: FakeServices, staff: APIClient, settings: Any
) -> None:
    settings.ACTUATOR_READ_TOKEN = ""
    r = staff.get("/api/control/kill-switch")
    assert r.status_code == 502 and "token is not configured" in r.json()["detail"]
    assert not services.calls


# ---------------------------------------------------------------------------- runner


@pytest.mark.django_db
def test_inject_validates_and_passes_409_through(services: FakeServices, staff: APIClient) -> None:
    ok = {
        "scenario_id": "cpu_stress-cartservice",
        "configuration": "full",
        "llm": "claude",
        "mode": "dry-run",
    }
    services.reply("POST", "/runs", 202, {"run_id": "r-new", "state": "starting"})
    r = staff.post("/api/control/inject", ok, format="json")
    assert r.status_code == 202 and r.json()["run_id"] == "r-new"
    assert services.bodies("/runs") == [ok]
    assert services.calls[-1].headers["Authorization"] == f"Bearer {RUNNER_TOKEN}"

    for bad, fld in (
        ({**ok, "scenario_id": "cpu_stress-frontend"}, "scenario_id"),
        ({**ok, "configuration": "x"}, "configuration"),
        ({**ok, "llm": "gpt"}, "llm"),
        ({**ok, "llm": None}, "llm"),
        ({**ok, "mode": "yolo"}, "mode"),
    ):
        r = staff.post("/api/control/inject", bad, format="json")
        assert r.status_code == 400 and fld in r.json(), (bad, r.json())
    assert len(services.bodies("/runs")) == 1

    # (a) and (g) run without an LLM and only in mode auto; (v) only as dry-run; (b) needs an LLM
    for conf in ("a", "g"):
        r = staff.post(
            "/api/control/inject", {**ok, "configuration": conf, "llm": None, "mode": "auto"}, format="json"
        )
        assert r.status_code == 202 and services.bodies("/runs")[-1]["llm"] is None
        r = staff.post("/api/control/inject", {**ok, "configuration": conf}, format="json")
        assert r.status_code == 400 and set(r.json()) == {"llm", "mode"}
        assert "must be null" in r.json()["llm"][0] and "must be auto" in r.json()["mode"][0]
    r = staff.post("/api/control/inject", {**ok, "configuration": "v", "mode": "auto"}, format="json")
    assert r.status_code == 400 and "must be dry-run" in r.json()["mode"][0]
    r = staff.post("/api/control/inject", {**ok, "configuration": "v"}, format="json")
    assert r.status_code == 202 and services.bodies("/runs")[-1]["configuration"] == "v"
    r = staff.post(
        "/api/control/inject", {**ok, "configuration": "b", "llm": None, "mode": "auto"}, format="json"
    )
    assert r.status_code == 400 and "required for configuration (b)" in r.json()["llm"][0]

    services.reply("POST", "/runs", 409, {"detail": "run r-new is active"})
    r = staff.post("/api/control/inject", ok, format="json")
    assert r.status_code == 409 and r.json() == {"detail": "run r-new is active"}


@pytest.mark.django_db
def test_inject_without_scenario_catalogue_is_503(
    services: FakeServices, staff: APIClient, settings: Any, tmp_path: Path
) -> None:
    settings.CONFIGS_DIR = tmp_path
    ok = {"scenario_id": "cpu_stress-cartservice", "configuration": "a", "llm": None, "mode": "auto"}
    r = staff.post("/api/control/inject", ok, format="json")
    assert r.status_code == 503 and "scenarios.yaml" in r.json()["detail"]
    assert not services.calls


@pytest.mark.django_db
def test_cleanup_and_runner_status(services: FakeServices, staff: APIClient, plain_user: APIClient) -> None:
    services.reply("POST", "/cleanup", 200, {"removed": ["stresschaos/x"]})
    services.reply("GET", "/status", 200, {"active": None, "last": "r-1"})
    assert plain_user.post("/api/control/cleanup").status_code == 403
    assert staff.post("/api/control/cleanup").json() == {"removed": ["stresschaos/x"]}
    assert staff.get("/api/control/runner-status").json() == {"active": None, "last": "r-1"}

    def timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    services.on("GET", "/status", timeout)
    r = staff.get("/api/control/runner-status")
    assert r.status_code == 502 and "runner: no answer within" in r.json()["detail"]


# ---------------------------------------------------------------------------- service events, websocket


@pytest.mark.django_db
def test_events_endpoint_auth_and_broadcast(
    settings: Any, events: Callable[[], dict[str, Any]], staff: APIClient
) -> None:
    settings.BRAIN_TOKEN = BRAIN_TOKEN
    settings.RUNNER_TOKEN = RUNNER_TOKEN
    body = {"run_id": RUN3, "stage": "localized", "detail": {"top3": ["cartservice"]}}
    assert APIClient().post("/api/control/events", body, format="json").status_code == 401
    assert staff.post("/api/control/events", body, format="json").status_code == 403  # not a service
    assert bearer("nope").post("/api/control/events", body, format="json").status_code == 401

    before = timezone.now()
    r = bearer(RUNNER_TOKEN).post("/api/control/events", body, format="json")
    assert r.status_code == 202
    ev = events()
    t = datetime.fromisoformat(ev.pop("t"))
    assert t.utcoffset() == timedelta(0) and before <= t <= timezone.now()  # server time, UTC
    assert ev == {"kind": "incident.stage", **body, "source": "runner"}

    sent = {"run_id": RUN3, "stage": "deciding", "t": "2026-10-20T14:00:05+02:00"}  # sender's clock
    r = bearer(BRAIN_TOKEN).post("/api/control/events", sent, format="json")
    assert r.status_code == 202 and r.json() == {"ok": True}
    assert events() == {
        "kind": "incident.stage",
        "run_id": RUN3,
        "stage": "deciding",
        "detail": {},
        "source": "brain",
        "t": "2026-10-20T12:00:05+00:00",
    }
    assert bearer(BRAIN_TOKEN).post("/api/control/events", {"stage": "x"}, format="json").status_code == 400


@pytest.mark.django_db
def test_record_written_event_imports_the_record(
    settings: Any, tmp_path: Path, events: Callable[[], dict[str, Any]]
) -> None:
    settings.RUNNER_TOKEN = RUNNER_TOKEN
    settings.RESULTS_DIR = tmp_path / "results"
    written = RunStore(settings.RESULTS_DIR).write(stage3_record())
    runner = bearer(RUNNER_TOKEN)

    def post(path: str) -> dict[str, Any]:
        body = {"run_id": RUN3, "stage": "record_written", "detail": {"path": path}}
        r = runner.post("/api/control/events", body, format="json")
        assert r.status_code == 202
        assert events()["stage"] == "record_written"  # broadcast in every case
        return r.json()  # type: ignore[no-any-return]

    # the runner's own mount point differs: found by <experiment>/<file> under RESULTS_DIR/raw
    out = post(f"/srv/elsewhere/raw/unit3/{written.name}")
    assert out == {"ok": True, "imported": RUN3}
    inc = Incident.objects.get(run_id=RUN3)
    assert inc.llm == "anthropic/claude-sonnet-5-5" and ActionAudit.objects.filter(incident=inc).count() == 3
    assert post(str(written))["imported"] == RUN3  # absolute path inside RESULTS_DIR, idempotent
    assert post(f"raw/unit3/{written.name}")["imported"] == RUN3  # relative to RESULTS_DIR

    outside = tmp_path / "evil.json"
    outside.write_text(written.read_text())
    out = post(str(outside))
    assert out["imported"] is None and "not found under RESULTS_DIR/raw" in out["import_error"]
    assert post("../../evil.json")["imported"] is None
    out = post("raw/unit3/missing.json")
    assert out["imported"] is None
    (settings.RESULTS_DIR / "raw" / "unit3" / "broken.json").write_text("{not json")
    out = post("raw/unit3/broken.json")
    assert out["imported"] is None and "ValidationError" in out["import_error"]
    r = runner.post("/api/control/events", {"run_id": RUN3, "stage": "record_written"}, format="json")
    assert r.json() == {"ok": True, "imported": None, "import_error": "detail.path missing"}
    assert Incident.objects.count() == 1


@pytest.mark.django_db
def test_scenarios_endpoint(plain_user: APIClient, settings: Any, tmp_path: Path) -> None:
    r = plain_user.get("/api/control/scenarios")
    assert r.status_code == 200
    by_id = {sc["id"]: sc for sc in r.json()}
    assert len(by_id) == 12
    cpu = by_id["cpu_stress-cartservice"]
    assert (cpu["fault_type"], cpu["target"]) == ("cpu_stress", "cartservice")
    assert cpu["params"]["stressors"]["cpu"]["workers"] == 1 and "kind" not in cpu["params"]
    assert by_id["bad_deploy-frontend"]["params"] == {
        "env": {"PRODUCT_CATALOG_SERVICE_ADDR": "productcatalogservice-broken:3550"}
    }
    assert APIClient().get("/api/control/scenarios").status_code in (401, 403)
    settings.CONFIGS_DIR = tmp_path
    r = plain_user.get("/api/control/scenarios")
    assert r.status_code == 503 and "scenarios.yaml" in r.json()["detail"]


@pytest.mark.django_db
def test_events_empty_server_token_never_matches(settings: Any) -> None:
    settings.BRAIN_TOKEN = ""
    settings.RUNNER_TOKEN = ""
    c = APIClient()
    c.credentials(HTTP_AUTHORIZATION="Bearer ")
    assert c.post("/api/control/events", {"run_id": "r", "stage": "s"}, format="json").status_code == 401


@pytest.mark.django_db(transaction=True)
def test_websocket_control_events_reach_staff_only() -> None:
    staff_user = User.objects.create_user("ws-admin", password="correct-horse-battery", is_staff=True)
    viewer = User.objects.create_user("ws-viewer", password="correct-horse-battery")

    async def scenario() -> None:
        sockets = {}
        for name, user in (("staff", staff_user), ("viewer", viewer)):
            comm = WebsocketCommunicator(EventsConsumer.as_asgi(), "/ws/events/")
            comm.scope["user"] = user
            connected, _ = await comm.connect()
            assert connected
            sockets[name] = comm
        layer = get_channel_layer()
        await layer.group_send(
            CONTROL_GROUP, {"type": "broadcast", "payload": {"kind": "approval.requested", "approval": {}}}
        )
        await layer.group_send(
            GROUP, {"type": "broadcast", "payload": {"kind": "incident.stage", "run_id": "r"}}
        )
        assert (await sockets["staff"].receive_json_from())["kind"] == "approval.requested"
        assert (await sockets["staff"].receive_json_from())["kind"] == "incident.stage"
        assert (await sockets["viewer"].receive_json_from())["kind"] == "incident.stage"
        assert await sockets["viewer"].receive_nothing()
        for comm in sockets.values():
            await comm.disconnect()

    async_to_sync(scenario)()


def test_publish_routes_kinds_to_groups(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, str]] = []

    class Layer:
        async def group_send(self, group: str, message: dict[str, Any]) -> None:
            sent.append((group, message["payload"]["kind"]))

    monkeypatch.setattr("apps.incidents.consumers.get_channel_layer", Layer)
    publish("incident.stage", {})
    publish("kill_switch.changed", {})
    publish("action.updated", {})
    assert sent == [
        (GROUP, "incident.stage"),
        (CONTROL_GROUP, "kill_switch.changed"),
        (CONTROL_GROUP, "action.updated"),
    ]
    with pytest.raises(ValueError, match="unknown event kind"):
        publish("nope", {})


# ---------------------------------------------------------------------------- configs


@pytest.mark.django_db
def test_config_validation_schema_and_seed(staff: APIClient, plain_user: APIClient, settings: Any) -> None:
    call_command("seed_configs", dir=str(settings.CONFIGS_DIR))
    snap = plain_user.get("/api/configs/snapshot").json()
    assert {"detector", "policy", "llm"} <= set(snap)
    assert snap["llm"]["prices_date"] == "2026-10-03" and "claude" in snap["llm"]["providers"]
    assert snap["policy"]["allowed"]["net_delay"] == ["restart_pod"]
    assert (
        snap["policy"]["version"],
        snap["policy"]["config_version"],
        snap["policy"]["format_version"],
    ) == (
        1,
        1,
        1,
    )

    policy = dict(ConfigVersion.active("policy").data)  # type: ignore[union-attr]
    assert plain_user.post("/api/configs/policy", {"data": policy}, format="json").status_code == 403
    r = staff.post("/api/configs/policy", {"data": {**policy, "k": "three"}}, format="json")
    assert r.status_code == 400 and r.json()["errors"][0]["loc"] == ["k"]
    bad_allowed = {**policy, "allowed": {"cpu_stress": ["rm_rf"]}}
    assert staff.post("/api/configs/policy", {"data": bad_allowed}, format="json").status_code == 400
    r = staff.post("/api/configs/policy", {"data": {**policy, "n_max": 2}, "comment": "fewer"}, format="json")
    assert r.status_code == 201 and r.json()["version"] == 2 and r.json()["data"]["n_max"] == 2
    snap = plain_user.get("/api/configs/snapshot").json()["policy"]
    assert (snap["version"], snap["config_version"], snap["format_version"]) == (2, 2, 1)

    # activate re-validates the stored version
    ConfigVersion.objects.filter(kind="policy", version=1).update(data={**policy, "k": "x"})
    r = staff.post("/api/configs/policy/1/activate")
    assert r.status_code == 400 and ConfigVersion.active("policy").version == 2  # type: ignore[union-attr]

    llm = json.loads(json.dumps(ConfigVersion.active("llm").data))  # type: ignore[union-attr]
    leaked = json.loads(json.dumps(llm))
    leaked["providers"]["claude"]["options"]["api_key"] = "whatever"
    r = staff.post("/api/configs/llm", {"data": leaked}, format="json")
    assert r.status_code == 400 and "providers.claude.options.api_key" in r.json()["detail"]
    for key in (
        "apiKey",
        "x-goog-api-key",
        "access_token",
        "client_secret",
        "password",
        "auth",
        "Authorization",
    ):
        bad = json.loads(json.dumps(llm))
        bad["providers"]["claude"]["options"][key] = "v"
        assert staff.post("/api/configs/llm", {"data": bad}, format="json").status_code == 400, key
    for value in ("sk-ant-api03-xxxx", "prefix sk-ant-api03-xxxx", "AIzaSyA1234567890abc", "Bearer abc.def"):
        bad = json.loads(json.dumps(llm))
        bad["providers"]["claude"]["options"]["headers"] = [{"x": value}]  # nested in a list
        assert staff.post("/api/configs/llm", {"data": bad}, format="json").status_code == 400, value
    r = staff.post("/api/configs/llm", {"data": llm}, format="json")  # max_tokens is not a secret
    assert r.status_code == 201

    r = plain_user.get("/api/configs/policy/schema")
    assert r.status_code == 200 and "allowed" in r.json()["properties"]
    r = plain_user.get("/api/configs/llm/schema")
    assert r.status_code == 200 and "providers" in r.json()["properties"]
    assert plain_user.get("/api/configs/detector/schema").status_code == 404
    assert plain_user.get("/api/configs/nope/schema").status_code == 404
