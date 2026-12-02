"""State machine, compare-and-set, audit log and kill switch of `ActionStore`."""

from __future__ import annotations

import os
import re
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DatabaseError

from rcagent_actuator.state import (
    LEGAL_TRANSITIONS,
    ActionStore,
    DuplicateKeyError,
    IllegalTransitionError,
    StateConflictError,
    append_only_ddl,
    engine_kwargs,
    utcnow,
)
from rcagent_core.schemas import ActionRequest


def _req(seq: int = 1, **kw: object) -> ActionRequest:
    return ActionRequest.model_validate(
        {"incident_id": "inc-1", "seq": seq, "action": "scale_up", "target": "cartservice", **kw}
    )


def test_insert_is_requested_and_key_is_unique(store: ActionStore) -> None:
    rec = store.insert(_req())
    assert rec.state == "requested"
    assert rec.t_requested.tzinfo is not None
    assert store.get_by_key("inc-1", 1) == rec
    with pytest.raises(DuplicateKeyError):
        store.insert(_req(target="frontend"))
    assert store.get_request(rec.action_id) == _req()


def test_full_path_and_audit_event_per_transition(store: ActionStore) -> None:
    rec = store.insert(_req())
    aid = rec.action_id
    store.transition(aid, "requested", "before_recorded", before={"replicas": 1}, undo={"replicas": 1})
    store.transition(aid, "before_recorded", "executing")
    done = store.transition(aid, "executing", "done", after={"replicas": 2}, t_done=utcnow())
    assert done.state == "done"
    assert done.before == {"replicas": 1}
    assert done.after == {"replicas": 2}
    assert done.undo == {"replicas": 1}
    assert done.t_done is not None and done.t_done.tzinfo is not None

    events = store.audit(aid)
    assert [(e.from_state, e.to_state) for e in events] == [
        (None, "requested"),
        ("requested", "before_recorded"),
        ("before_recorded", "executing"),
        ("executing", "done"),
    ]
    assert events[1].detail["before"] == {"replicas": 1}  # the "before" state is in the audit log
    assert all(e.kind == "action" for e in events)


@pytest.mark.parametrize(
    ("from_state", "to_state"),
    [
        ("requested", "executing"),  # skipping "before" is impossible
        ("requested", "done"),
        ("done", "executing"),
        ("refused", "before_recorded"),
        ("rolled_back", "done"),
    ],
)
def test_illegal_transition_raises(store: ActionStore, from_state: str, to_state: str) -> None:
    assert (from_state, to_state) not in LEGAL_TRANSITIONS
    rec = store.insert(_req())
    with pytest.raises(IllegalTransitionError):
        store.transition(rec.action_id, from_state, to_state)  # type: ignore[arg-type]
    assert store.get(rec.action_id).state == "requested"  # type: ignore[union-attr]
    assert len(store.audit(rec.action_id)) == 1


def test_compare_and_set_mismatch_raises(store: ActionStore) -> None:
    rec = store.insert(_req())
    with pytest.raises(StateConflictError):
        store.transition(rec.action_id, "before_recorded", "executing")  # legal pair, wrong current state
    store.transition(rec.action_id, "requested", "before_recorded")
    with pytest.raises(StateConflictError):  # a second identical transition (e.g. a racing worker)
        store.transition(rec.action_id, "requested", "before_recorded")
    assert len(store.audit(rec.action_id)) == 2


def test_failed_to_rolled_back_needs_undo(store: ActionStore) -> None:
    rec = store.insert(_req(action="restart_pod"))
    store.transition(rec.action_id, "requested", "before_recorded", undo=None)
    store.transition(rec.action_id, "before_recorded", "executing")
    store.transition(rec.action_id, "executing", "failed", error="boom")
    with pytest.raises(IllegalTransitionError):
        store.transition(rec.action_id, "failed", "rolled_back")


def test_unknown_transition_field_rejected(store: ActionStore) -> None:
    rec = store.insert(_req())
    with pytest.raises(TypeError):
        store.transition(rec.action_id, "requested", "refused", state="done")


def test_audit_log_is_append_only(store: ActionStore) -> None:
    store.insert(_req())
    with store.engine.begin() as conn, pytest.raises(DatabaseError):
        conn.execute(text("UPDATE actuator_audit SET to_state = 'done'"))
    with store.engine.begin() as conn, pytest.raises(DatabaseError):
        conn.execute(text("DELETE FROM actuator_audit"))
    assert len(store.audit()) == 1


def test_open_actions_and_list(store: ActionStore) -> None:
    a = store.insert(_req(1))
    b = store.insert(_req(2))
    c = store.insert(ActionRequest(incident_id="inc-2", seq=1, action="restart_pod", target="frontend"))
    store.transition(a.action_id, "requested", "before_recorded")
    store.transition(b.action_id, "requested", "before_recorded")
    store.transition(b.action_id, "before_recorded", "executing")
    store.transition(c.action_id, "requested", "refused", error="kill switch: x")
    assert {r.action_id for r in store.open_actions()} == {a.action_id, b.action_id}
    assert [r.seq for r in store.list(incident_id="inc-1")] == [1, 2]
    assert len(store.list()) == 3
    assert store.list(since=utcnow() + timedelta(seconds=5)) == []
    assert len(store.list(since=utcnow() - timedelta(minutes=1))) == 3


def test_kill_switch_persisted_and_audited(store: ActionStore) -> None:
    assert store.kill_switch().enabled is False
    ks = store.set_kill_switch(True, "maintenance", "dmytro")
    assert ks.enabled and ks.reason == "maintenance" and ks.changed_by == "dmytro"
    assert ks.changed_at is not None
    store.set_kill_switch(False, "done", "dmytro")
    assert store.kill_switch().enabled is False
    events = [e for e in store.audit() if e.kind == "kill_switch"]
    assert [(e.from_state, e.to_state) for e in events] == [(None, "on"), ("on", "off")]
    assert events[0].detail == {"reason": "maintenance", "changed_by": "dmytro"}


def test_kill_switch_env_overrides_db(store: ActionStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.set_kill_switch(False, "", "test")
    monkeypatch.setenv("KILL_SWITCH", "1")
    ks = store.kill_switch()
    assert ks.enabled is True
    assert ks.env_override is True


def test_store_on_file_survives_reopen(tmp_path: object) -> None:
    url = f"sqlite:///{tmp_path}/actuator.db"
    first = ActionStore(url)
    rec = first.insert(_req())
    first.set_kill_switch(True, "persisted", "test")
    second = ActionStore(url)  # a restarted process
    assert second.get(rec.action_id) == rec
    assert second.kill_switch().reason == "persisted"


def test_append_only_ddl_per_dialect() -> None:
    pg = append_only_ddl("postgresql")
    assert any("CREATE OR REPLACE FUNCTION actuator_audit_append_only()" in d for d in pg)
    assert any("BEFORE UPDATE OR DELETE ON actuator_audit" in d and "FOR EACH ROW" in d for d in pg)
    assert any("BEFORE TRUNCATE ON actuator_audit" in d for d in pg)
    # neither `%` (psycopg placeholders) nor `:word` (SQLAlchemy binds) may appear in text() DDL
    assert not any("%" in d or re.search(r":\w", d) for d in pg)
    assert len(append_only_ddl("sqlite")) == 2
    assert append_only_ddl("mysql") == ()

    kw = engine_kwargs("postgresql+psycopg://u:p@postgres:5432/rcagent", schema="actuator")
    assert kw["connect_args"] == {"options": "-csearch_path=actuator"}
    assert kw["pool_pre_ping"] is True
    assert "poolclass" in engine_kwargs("sqlite://")


@pytest.mark.live
def test_postgres_audit_is_append_only() -> None:
    """Needs a disposable PostgreSQL ≥ 14: ACTUATOR_TEST_PG_URL=postgresql+psycopg://…"""
    url = os.environ.get("ACTUATOR_TEST_PG_URL")
    if not url:
        pytest.skip("ACTUATOR_TEST_PG_URL not set")
    store = ActionStore(url, schema="actuator_test")
    ActionStore(url, schema="actuator_test")  # second start: DDL is idempotent
    rec = store.insert(_req(incident_id=f"pg-{uuid.uuid4().hex}"))
    store.transition(rec.action_id, "requested", "refused", error="kill_switch: test")
    assert [e.to_state for e in store.audit(rec.action_id)] == ["requested", "refused"]
    for stmt in (
        "UPDATE actuator_audit SET to_state = 'done'",
        "DELETE FROM actuator_audit",
        "TRUNCATE actuator_audit",
    ):
        with store.engine.begin() as conn, pytest.raises(DatabaseError, match="append-only"):
            conn.execute(text(stmt))
    assert len(store.audit(rec.action_id)) == 2
    with store.engine.connect() as conn:
        assert conn.execute(text("SELECT current_schema()")).scalar() == "actuator_test"
