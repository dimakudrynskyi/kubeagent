"""Failed startup recovery blocks new actions (503, lazy retry); undo rollout-wait timeouts are
re-judged against the cluster; a failed undo can be retried as a new, audited attempt."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from rcagent_actuator.app import ERR_RECOVERY_PENDING
from rcagent_actuator.k8s import RolloutError
from rcagent_actuator.recovery import ERR_UNDO_FAILED, ERR_UNDO_WAIT_TIMEOUT, NOTE_WAIT_TIMEOUT
from rcagent_actuator.state import ActionStore, IllegalTransitionError, utcnow
from rcagent_core.schemas import ActionRequest, RollbackRecord


def _body(seq: int = 1, action: str = "scale_up", target: str = "frontend", **kw: Any) -> dict[str, Any]:
    return {"incident_id": "inc-1", "seq": seq, "action": action, "target": target, **kw}


def _unreachable(_: tuple[Any, ...]) -> None:
    raise ConnectionError("api server unreachable")


# ---------------------------------------------------------------------------- failed startup recovery


def test_failed_startup_recovery_answers_503_until_reconciled(
    make_client: Any, store: ActionStore, cluster: Any, interrupted: Any, auth: dict[str, str]
) -> None:
    stuck = interrupted(ActionRequest(incident_id="inc-0", seq=1, action="scale_up", target="frontend"))
    cluster.hooks["deployment_state"] = _unreachable
    c = make_client()  # startup recovery cannot read the cluster
    assert store.get(stuck.action_id).state == "executing"  # type: ignore[union-attr]
    assert c.get("/health").json()["recovery_pending"] == 1

    r = c.post("/actions", json=_body(), headers=auth)
    assert r.status_code == 503
    assert r.json()["detail"].startswith(ERR_RECOVERY_PENDING)
    assert stuck.action_id in r.json()["detail"]
    assert [a.action_id for a in store.list()] == [stuck.action_id]  # nothing inserted
    assert cluster.writes == []

    del cluster.hooks["deployment_state"]  # the cluster is back
    r = c.post("/actions", json=_body(), headers=auth)
    assert r.status_code == 201 and r.json()["state"] == "done"
    assert store.get(stuck.action_id).state == "failed"  # type: ignore[union-attr]  # reconciled first
    assert c.get("/health").json()["recovery_pending"] == 0


def test_replay_and_rollback_still_served_while_recovery_pending(
    make_client: Any, store: ActionStore, cluster: Any, interrupted: Any, auth: dict[str, str]
) -> None:
    first = make_client()
    done = first.post("/actions", json=_body(target="cartservice"), headers=auth).json()
    interrupted(ActionRequest(incident_id="inc-0", seq=1, action="scale_up", target="frontend"))

    def unreachable_frontend(args: tuple[Any, ...]) -> None:
        if args[0] == "frontend":
            raise ConnectionError("api server unreachable")

    cluster.hooks["deployment_state"] = unreachable_frontend
    c = make_client()
    replay = c.post("/actions", json=_body(target="cartservice"), headers=auth)
    assert replay.status_code == 200 and replay.json() == done
    assert c.post("/actions", json=_body(seq=2, target="cartservice"), headers=auth).status_code == 503
    rb = c.post(f"/actions/{done['action_id']}/rollback", headers=auth)
    assert rb.status_code == 200 and rb.json()["restored"] is True


def test_lazy_recovery_touches_only_rows_left_open_at_startup(
    client: TestClient, store: ActionStore, interrupted: Any
) -> None:
    actuator = client.app.state.actuator  # type: ignore[attr-defined]
    in_flight = interrupted(
        ActionRequest(incident_id="inc-9", seq=1, action="scale_up", target="cartservice")
    )
    actuator.pending_recovery = frozenset({"gone-row"})  # left open at startup, closed since
    actuator.ensure_recovered()
    assert actuator.pending_recovery == frozenset()
    assert store.get(in_flight.action_id).state == "executing"  # type: ignore[union-attr]  # untouched


# ---------------------------------------------------------------------------- undo wait timeout


def test_undo_wait_timeout_with_spec_restored_is_restored(
    client: TestClient, auth: dict[str, str], cluster: Any
) -> None:
    rec = client.post("/actions", json=_body(), headers=auth).json()
    cluster.fail_on["wait_ready"] = RolloutError("deployment/frontend not Ready within 120s")
    rb = client.post(f"/actions/{rec['action_id']}/rollback", headers=auth).json()
    assert rb["restored"] is True
    assert rb["error"].startswith(ERR_UNDO_WAIT_TIMEOUT)
    assert rb["after"] == {"note": NOTE_WAIT_TIMEOUT}
    assert cluster.deployments["frontend"]["replicas"] == 1


def test_undo_wait_timeout_with_spec_not_restored_is_a_failure(
    client: TestClient, auth: dict[str, str], cluster: Any
) -> None:
    rec = client.post("/actions", json=_body(), headers=auth).json()

    def drift_then_timeout(_: tuple[Any, ...]) -> None:
        cluster.deployments["frontend"]["replicas"] = 3  # someone else changed the spec meanwhile
        raise RolloutError("deployment/frontend not Ready within 120s")

    cluster.hooks["wait_ready"] = drift_then_timeout
    rb = client.post(f"/actions/{rec['action_id']}/rollback", headers=auth).json()
    assert rb["restored"] is False
    assert rb["error"].startswith(ERR_UNDO_FAILED)


def test_other_undo_errors_stay_failures(client: TestClient, auth: dict[str, str], cluster: Any) -> None:
    rec = client.post("/actions", json=_body(), headers=auth).json()
    cluster.fail_on["scale"] = ConnectionError("api server unreachable")
    rb = client.post(f"/actions/{rec['action_id']}/rollback", headers=auth).json()
    assert rb["restored"] is False
    assert rb["error"].startswith(ERR_UNDO_FAILED)


# ---------------------------------------------------------------------------- undo retry


def test_failed_undo_can_be_retried_as_a_new_audited_attempt(
    client: TestClient, auth: dict[str, str], cluster: Any, store: ActionStore
) -> None:
    rec = client.post("/actions", json=_body(), headers=auth).json()
    aid = rec["action_id"]
    cluster.fail_on["scale"] = ConnectionError("api server unreachable")
    failed = client.post(f"/actions/{aid}/rollback", headers=auth).json()
    assert failed["restored"] is False
    assert cluster.deployments["frontend"]["replicas"] == 2

    n = len(cluster.writes)
    assert client.post(f"/actions/{aid}/rollback", headers=auth).json() == failed  # plain re-POST: stored
    assert len(cluster.writes) == n

    retried = client.post(f"/actions/{aid}/rollback?retry=true", headers=auth)
    assert retried.status_code == 200
    assert retried.json()["restored"] is True and retried.json()["error"] is None
    assert cluster.deployments["frontend"]["replicas"] == 1
    assert client.get(f"/actions/{aid}", headers=auth).json()["state"] == "rolled_back"
    assert store.get_rollback(aid).restored is True  # type: ignore[union-attr]
    assert store.rollback_attempts(aid) == 2

    audit = store.audit(aid)
    assert [(e.from_state, e.to_state) for e in audit][-4:] == [
        (None, "rollback_started"),
        ("done", "rolled_back"),  # attempt 1 (restored=False)
        (None, "rollback_retry_started"),
        ("rolled_back", "rolled_back"),  # attempt 2
    ]
    transitions = [e for e in audit if e.kind == "action" and e.to_state == "rolled_back"]
    assert [t.detail["rollback"]["restored"] for t in transitions] == [False, True]  # both kept
    [started] = [e for e in audit if e.to_state == "rollback_retry_started"]
    assert started.detail == {"attempt": 2}

    n = len(cluster.writes)  # retry after success: the stored record, no write
    again = client.post(f"/actions/{aid}/rollback?retry=true", headers=auth).json()
    assert again["restored"] is True and again == retried.json()
    assert len(cluster.writes) == n


def test_retry_on_never_rolled_back_action_is_a_first_rollback(
    client: TestClient, auth: dict[str, str], cluster: Any
) -> None:
    rec = client.post("/actions", json=_body(), headers=auth).json()
    rb = client.post(f"/actions/{rec['action_id']}/rollback?retry=true", headers=auth).json()
    assert rb["restored"] is True
    assert cluster.deployments["frontend"]["replicas"] == 1


def test_retry_transition_needs_a_failed_stored_rollback(store: ActionStore) -> None:
    rec = store.insert(ActionRequest(incident_id="i", seq=1, action="scale_up", target="frontend"))
    store.transition(rec.action_id, "requested", "before_recorded", before={"replicas": 1}, undo={"op": "x"})
    store.transition(rec.action_id, "before_recorded", "executing")
    store.transition(rec.action_id, "executing", "done")
    ok = RollbackRecord(action_id=rec.action_id, t_start=utcnow(), restored=True)
    store.transition(rec.action_id, "done", "rolled_back", rollback=ok)
    with pytest.raises(IllegalTransitionError):
        store.transition(rec.action_id, "rolled_back", "rolled_back", rollback=ok)
