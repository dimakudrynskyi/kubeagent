"""HTTP API: auth, idempotency, kill switch, dry-run, execution order, rollback."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rcagent_actuator import ERR_BEFORE_UNAVAILABLE, ERR_KILL_SWITCH
from rcagent_actuator.app import create_app
from rcagent_actuator.state import ActionStore

TOKEN = "test-token"  # noqa: S105


def _body(seq: int = 1, action: str = "scale_up", target: str = "frontend", **kw: Any) -> dict[str, Any]:
    return {"incident_id": "inc-1", "seq": seq, "action": action, "target": target, **kw}


# ---------------------------------------------------------------------------- auth, health


def test_health_is_open_and_reports_state(client: TestClient) -> None:
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["db"] is True
    assert body["kill_switch"]["enabled"] is False
    assert body["open_actions"] == 0


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/actions"),
        ("get", "/actions"),
        ("get", "/actions/x"),
        ("post", "/actions/x/rollback"),
        ("get", "/kill-switch"),
        ("post", "/kill-switch"),
    ],
)
def test_everything_else_needs_the_bearer_token(client: TestClient, method: str, path: str) -> None:
    assert getattr(client, method)(path).status_code == 401
    assert getattr(client, method)(path, headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_no_configured_token_rejects_everything(make_client: Any, auth: dict[str, str]) -> None:
    c = make_client(token=None)
    assert c.get("/actions", headers=auth).status_code == 401
    assert c.get("/health").status_code == 200


# ---------------------------------------------------------------------------- execution


def test_new_action_executes_and_is_persisted(client: TestClient, auth: dict[str, str], cluster: Any) -> None:
    r = client.post("/actions", json=_body(), headers=auth)
    assert r.status_code == 201
    rec = r.json()
    assert rec["state"] == "done"
    assert rec["before"]["replicas"] == 1
    assert rec["after"]["replicas"] == 2
    assert rec["undo"] == {"op": "scale_to_before", "replicas": 1}
    assert rec["dry_run"] is False
    assert rec["t_before_recorded"] and rec["t_done"]
    assert client.get(f"/actions/{rec['action_id']}", headers=auth).json() == rec
    assert [a["action_id"] for a in client.get("/actions?incident_id=inc-1", headers=auth).json()] == [
        rec["action_id"]
    ]
    assert client.get("/actions?incident_id=other", headers=auth).json() == []
    assert client.get("/actions/nope", headers=auth).status_code == 404


def test_executing_is_persisted_before_the_first_write(
    client: TestClient, auth: dict[str, str], cluster: Any, store: ActionStore
) -> None:
    seen: list[str] = []
    cluster.on_write = lambda method: seen.append(store.list()[0].state)
    client.post("/actions", json=_body(action="restart_pod", target="cartservice"), headers=auth)
    assert seen == ["executing", "executing"]  # two pod deletions, both under `executing`


def test_audit_event_for_every_transition(
    client: TestClient, auth: dict[str, str], store: ActionStore
) -> None:
    rec = client.post("/actions", json=_body(), headers=auth).json()
    assert [e.to_state for e in store.audit(rec["action_id"])] == [
        "requested",
        "before_recorded",
        "executing",
        "done",
    ]


def test_idempotent_replay_returns_stored_record_without_reexecuting(
    client: TestClient, auth: dict[str, str], cluster: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    first = client.post("/actions", json=_body(), headers=auth)
    n_writes = len(cluster.writes)
    assert n_writes == 1

    again = client.post("/actions", json=_body(), headers=auth)
    differs = client.post("/actions", json=_body(target="cartservice", params={"delta": 2}), headers=auth)

    assert first.status_code == 201
    assert again.status_code == 200 and again.json() == first.json()
    assert differs.status_code == 200 and differs.json() == first.json()
    assert len(cluster.writes) == n_writes
    assert cluster.deployments["frontend"]["replicas"] == 2
    captured = capsys.readouterr()
    assert "action_replay_differs" in captured.out + captured.err


def test_concurrent_same_key_executes_once(
    tmp_path: Any, cluster: Any, policy: Any, auth: dict[str, str]
) -> None:
    store = ActionStore(f"sqlite:///{tmp_path}/actuator.db")  # real file: concurrent connections
    results: list[int] = []
    with TestClient(create_app(store, cluster, policy, TOKEN)) as client:

        def post() -> None:
            results.append(client.post("/actions", json=_body(), headers=auth).status_code)

        threads = [threading.Thread(target=post) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    assert sorted(results) == [200, 200, 200, 201]
    assert [m for m, _ in cluster.writes] == ["scale"]
    assert len(store.list()) == 1


def test_failed_action_records_error(
    client: TestClient, auth: dict[str, str], cluster: Any, store: ActionStore
) -> None:
    rec = client.post(
        "/actions", json=_body(action="traffic_limit", target="cartservice"), headers=auth
    ).json()
    assert rec["state"] == "failed"
    assert "only to 'frontend'" in rec["error"]
    assert rec["undo"] is None  # nothing was written, so a rollback must not write either
    assert cluster.writes == []
    assert [e.to_state for e in store.audit(rec["action_id"])] == ["requested", "before_recorded", "failed"]
    assert client.post(f"/actions/{rec['action_id']}/rollback", headers=auth).status_code == 409


@pytest.mark.parametrize("mode", ["auto", "dry-run"])
def test_invalid_action_fails_in_both_modes(
    client: TestClient, auth: dict[str, str], cluster: Any, mode: str
) -> None:
    cluster.scale("cartservice", 3)
    cluster.calls.clear()
    rec = client.post("/actions", json=_body(target="cartservice", mode=mode), headers=auth).json()
    assert rec["state"] == "failed"
    assert rec["dry_run"] is False
    assert rec["error"].startswith("max_replicas reached")
    assert rec["before"]["replicas"] == 3
    assert rec["undo"] is None
    assert cluster.writes == []


def test_k8s_error_during_execution_is_failed(client: TestClient, auth: dict[str, str], cluster: Any) -> None:
    cluster.fail_on["scale"] = RuntimeError("403 forbidden")
    rec = client.post("/actions", json=_body(), headers=auth).json()
    assert rec["state"] == "failed"
    assert rec["error"] == "403 forbidden"


def test_before_not_recordable_is_refused(client: TestClient, auth: dict[str, str], cluster: Any) -> None:
    cluster.fail_on["deployment_state"] = ConnectionError("api server unreachable")
    rec = client.post("/actions", json=_body(), headers=auth).json()
    assert rec["state"] == "refused"
    assert rec["error"].startswith(ERR_BEFORE_UNAVAILABLE)
    assert rec["error"] == "before_unavailable: api server unreachable"
    assert cluster.writes == []


# ---------------------------------------------------------------------------- kill switch


def test_kill_switch_refuses_before_executing_with_no_k8s_calls(
    client: TestClient, auth: dict[str, str], cluster: Any, store: ActionStore
) -> None:
    r = client.post(
        "/kill-switch", json={"enabled": True, "reason": "demo", "changed_by": "dmytro"}, headers=auth
    )
    assert r.status_code == 200 and r.json()["enabled"] is True
    assert client.get("/kill-switch", headers=auth).json()["reason"] == "demo"

    rec = client.post("/actions", json=_body(), headers=auth).json()

    assert rec["state"] == "refused"
    assert rec["error"] == "kill_switch: demo"
    assert rec["error"].startswith(ERR_KILL_SWITCH)
    assert rec["before"] == {}
    assert cluster.calls == []  # not even a read
    assert [e.to_state for e in store.audit(rec["action_id"])] == ["requested", "refused"]

    client.post("/kill-switch", json={"enabled": False, "reason": "", "changed_by": "dmytro"}, headers=auth)
    assert client.post("/actions", json=_body(seq=2), headers=auth).json()["state"] == "done"


def test_env_kill_switch_overrides_db(
    client: TestClient, auth: dict[str, str], cluster: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    client.post("/kill-switch", json={"enabled": False, "reason": "", "changed_by": "x"}, headers=auth)
    monkeypatch.setenv("KILL_SWITCH", "1")
    rec = client.post("/actions", json=_body(), headers=auth).json()
    assert rec["state"] == "refused"
    assert cluster.writes == []
    ks = client.get("/kill-switch", headers=auth).json()
    assert ks["enabled"] is True and ks["env_override"] is True


# ---------------------------------------------------------------------------- dry-run


def test_dry_run_records_before_without_writes(
    client: TestClient, auth: dict[str, str], cluster: Any
) -> None:
    rec = client.post("/actions", json=_body(mode="dry-run"), headers=auth).json()
    assert rec["state"] == "done"
    assert rec["dry_run"] is True
    assert rec["before"] == {
        "replicas": 1,
        "ready_replicas": 1,
        "pods": cluster.deployment_state("frontend")["pods"],
    }
    assert rec["undo"] == {"op": "scale_to_before", "replicas": 1}
    assert rec["after"] == {}
    assert cluster.writes == []


def test_dry_run_only_guard_overrides_mode(make_client: Any, auth: dict[str, str], cluster: Any) -> None:
    c = make_client(dry_run_only=True)
    rec = c.post("/actions", json=_body(mode="auto"), headers=auth).json()
    assert rec["dry_run"] is True
    assert cluster.writes == []
    assert c.get("/health").json()["dry_run_only"] is True


def test_human_approve_executes_like_auto(client: TestClient, auth: dict[str, str]) -> None:
    rec = client.post("/actions", json=_body(mode="human-approve"), headers=auth).json()
    assert rec["state"] == "done" and rec["dry_run"] is False


# ---------------------------------------------------------------------------- rollback


def test_rollback_restores_and_is_idempotent(
    client: TestClient, auth: dict[str, str], cluster: Any, store: ActionStore
) -> None:
    rec = client.post("/actions", json=_body(), headers=auth).json()
    assert cluster.deployments["frontend"]["replicas"] == 2

    r1 = client.post(f"/actions/{rec['action_id']}/rollback", headers=auth)
    n_writes = len(cluster.writes)
    r2 = client.post(f"/actions/{rec['action_id']}/rollback", headers=auth)

    assert r1.status_code == 200
    rb = r1.json()
    assert rb["restored"] is True
    assert rb["after"]["replicas"] == 1
    assert rb["error"] is None
    assert r2.json() == rb
    assert len(cluster.writes) == n_writes  # second call did not undo again
    assert cluster.deployments["frontend"]["replicas"] == 1
    assert client.get(f"/actions/{rec['action_id']}", headers=auth).json()["state"] == "rolled_back"
    assert [e.to_state for e in store.audit(rec["action_id"])][-2:] == ["rollback_started", "rolled_back"]


def test_rollback_allowed_while_kill_switch_on(
    client: TestClient, auth: dict[str, str], cluster: Any
) -> None:
    rec = client.post(
        "/actions", json=_body(action="rollback_deployment", target="checkoutservice"), headers=auth
    )
    rec_json = rec.json()
    assert rec_json["state"] == "done"
    assert cluster.deployments["checkoutservice"]["template"]["spec"]["containers"][0]["env"] == {}
    client.post("/kill-switch", json={"enabled": True, "reason": "stop", "changed_by": "x"}, headers=auth)

    rb = client.post(f"/actions/{rec_json['action_id']}/rollback", headers=auth).json()

    assert rb["restored"] is True
    env = cluster.deployments["checkoutservice"]["template"]["spec"]["containers"][0]["env"]
    assert env == {"EXTRA_LATENCY": "500ms"}  # rolled forward to the recorded "before"


def test_rollback_of_failed_action_with_undo(client: TestClient, auth: dict[str, str], cluster: Any) -> None:
    cluster.fail_on["wait_pods_ready"] = RuntimeError("not Ready within 180s")
    rec = client.post("/actions", json=_body(), headers=auth).json()
    assert rec["state"] == "failed"
    assert cluster.deployments["frontend"]["replicas"] == 2  # the write went through
    rb = client.post(f"/actions/{rec['action_id']}/rollback", headers=auth).json()
    assert rb["restored"] is True
    assert cluster.deployments["frontend"]["replicas"] == 1


def test_scale_up_done_with_crash_looping_old_pod_and_rollback(
    client: TestClient, auth: dict[str, str], cluster: Any
) -> None:
    cluster.scale("cartservice", 1)
    cluster.not_ready.update(cluster.deployment_state("cartservice")["pods"])
    cluster.calls.clear()
    rec = client.post("/actions", json=_body(target="cartservice"), headers=auth).json()
    assert rec["state"] == "done" and rec["error"] is None
    assert rec["before"]["ready_replicas"] == 0 and rec["after"]["ready_replicas"] == 1
    rb = client.post(f"/actions/{rec['action_id']}/rollback", headers=auth).json()
    assert rb["restored"] is True and cluster.deployments["cartservice"]["replicas"] == 1


def test_scale_up_failed_when_new_pod_not_ready(
    client: TestClient, auth: dict[str, str], cluster: Any
) -> None:
    def all_crash(args: tuple[Any, ...]) -> None:
        cluster.not_ready.update(cluster.deployment_state("frontend")["pods"])

    cluster.hooks["wait_pods_ready"] = all_crash
    rec = client.post("/actions", json=_body(), headers=auth).json()
    assert rec["state"] == "failed"
    assert "deployment/frontend: 1 new pod(s) not Ready within 180s" in rec["error"]
    assert rec["undo"] == {"op": "scale_to_before", "replicas": 1}


def test_rollback_of_dry_run_is_noop(client: TestClient, auth: dict[str, str], cluster: Any) -> None:
    rec = client.post("/actions", json=_body(mode="dry-run"), headers=auth).json()
    rb = client.post(f"/actions/{rec['action_id']}/rollback", headers=auth).json()
    assert rb["restored"] is True
    assert cluster.writes == []


def test_rollback_failure_is_recorded(client: TestClient, auth: dict[str, str], cluster: Any) -> None:
    rec = client.post("/actions", json=_body(), headers=auth).json()
    cluster.fail_on["scale"] = RuntimeError("api down")
    rb = client.post(f"/actions/{rec['action_id']}/rollback", headers=auth).json()
    assert rb["restored"] is False
    assert rb["error"] == "undo failed: api down"


def test_rollback_rejected_without_undo_or_in_wrong_state(
    client: TestClient, auth: dict[str, str], cluster: Any
) -> None:
    restart = client.post("/actions", json=_body(action="restart_pod"), headers=auth).json()
    assert client.post(f"/actions/{restart['action_id']}/rollback", headers=auth).status_code == 409
    client.post("/kill-switch", json={"enabled": True, "reason": "x", "changed_by": "x"}, headers=auth)
    refused = client.post("/actions", json=_body(seq=2), headers=auth).json()
    assert client.post(f"/actions/{refused['action_id']}/rollback", headers=auth).status_code == 409
    assert client.post("/actions/nope/rollback", headers=auth).status_code == 404


def test_rollback_when_cluster_already_at_before_makes_no_write(
    client: TestClient, auth: dict[str, str], cluster: Any
) -> None:
    rec = client.post("/actions", json=_body(), headers=auth).json()
    cluster.scale("frontend", 1)  # someone (or a crashed undo) already restored it
    cluster.calls.clear()
    rb = client.post(f"/actions/{rec['action_id']}/rollback", headers=auth).json()
    assert rb["restored"] is True
    assert rb["after"] == {"note": "already at before"}
    assert cluster.writes == []


# ---------------------------------------------------------------------------- kill switch mid-flight


def _wait_until(cond: Any, timeout_s: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.01)


@pytest.fixture
def file_client(make_client: Any, tmp_path: Any) -> tuple[TestClient, ActionStore]:
    """Client on a file-backed store: several threads use the database at once."""
    store = ActionStore(f"sqlite:///{tmp_path}/actuator.db")
    return make_client(store=store), store


def test_kill_switch_flipped_while_waiting_for_target_lock(
    file_client: tuple[TestClient, ActionStore], auth: dict[str, str], cluster: Any
) -> None:
    client, store = file_client
    results: list[dict[str, Any]] = []
    with client.app.state.actuator.locks.hold("frontend"):  # type: ignore[attr-defined]
        t = threading.Thread(
            target=lambda: results.append(client.post("/actions", json=_body(), headers=auth).json())
        )
        t.start()
        _wait_until(lambda: len(store.list()) == 1)  # inserted as `requested`, now waiting on the lock
        store.set_kill_switch(True, "flipped while queued", "test")
    t.join(5)
    assert results[0]["state"] == "refused"
    assert results[0]["error"] == "kill_switch: flipped while queued"
    assert cluster.writes == []


def test_kill_switch_flipped_right_before_executing(
    client: TestClient, auth: dict[str, str], cluster: Any, store: ActionStore
) -> None:
    # flips after the first check, while "before" is being recorded
    cluster.hooks["deployment_state"] = lambda args: store.set_kill_switch(True, "late", "test")
    rec = client.post("/actions", json=_body(), headers=auth).json()
    assert rec["state"] == "failed"
    assert rec["error"] == "kill_switch: late"
    assert rec["undo"] is None
    assert rec["before"]["replicas"] == 1
    assert cluster.writes == []
    assert [e.to_state for e in store.audit(rec["action_id"])][-2:] == ["before_recorded", "failed"]


def test_kill_switch_stops_restart_between_pods(
    client: TestClient, auth: dict[str, str], cluster: Any, store: ActionStore
) -> None:
    cluster.hooks["wait_ready"] = lambda args: store.set_kill_switch(True, "stop now", "test")
    rec = client.post("/actions", json=_body(action="restart_pod", target="cartservice"), headers=auth).json()
    assert rec["state"] == "failed"
    assert rec["error"].startswith("kill_switch: stop now (restart stopped after 1 of 2 pods)")
    assert rec["after"]["replaced"] == [rec["before"]["pods"][0]]
    assert rec["after"]["not_replaced"] == [rec["before"]["pods"][1]]
    assert [m for m, _ in cluster.writes] == ["delete_pod"]


def test_two_keys_on_one_target_are_serialized(
    file_client: tuple[TestClient, ActionStore], auth: dict[str, str], cluster: Any
) -> None:
    client, store = file_client
    entered, release = threading.Event(), threading.Event()
    calls = {"n": 0}

    def block_first(args: tuple[Any, ...]) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            entered.set()
            release.wait(5)

    cluster.hooks["wait_pods_ready"] = block_first
    results: dict[int, dict[str, Any]] = {}

    def post(seq: int) -> None:
        results[seq] = client.post("/actions", json=_body(seq=seq), headers=auth).json()

    first = threading.Thread(target=post, args=(1,))
    first.start()
    assert entered.wait(5)  # action 1 is executing (inside wait_pods_ready), holding the target lock
    second = threading.Thread(target=post, args=(2,))
    second.start()
    _wait_until(lambda: len(store.list()) == 2)
    time.sleep(0.2)
    [rec2] = [r for r in store.list() if r.seq == 2]
    assert rec2.state == "requested"  # queued behind action 1, nothing recorded or written
    assert [a for m, a in cluster.writes] == [("frontend", 2)]
    release.set()
    first.join(5)
    second.join(5)
    assert results[1]["state"] == "done" and results[2]["state"] == "done"
    assert results[2]["before"]["replicas"] == 2  # "before" of action 2 recorded after action 1 finished
    assert [a for m, a in cluster.writes] == [("frontend", 2), ("frontend", 3)]


def test_list_is_bounded(client: TestClient, auth: dict[str, str]) -> None:
    for seq in range(1, 4):
        client.post("/actions", json=_body(seq=seq, mode="dry-run"), headers=auth)
    assert len(client.get("/actions?limit=2", headers=auth).json()) == 2
    assert len(client.get("/actions", headers=auth).json()) == 3
    assert client.get("/actions?limit=0", headers=auth).status_code == 422


# ---------------------------------------------------------------------------- token scopes

READ_TOKEN = "read-token"  # noqa: S105

SCOPE_MATRIX = [
    # method, path, full, read
    ("post", "/actions", True, False),
    ("post", "/actions/{id}/rollback", True, False),
    ("get", "/actions", True, True),
    ("get", "/actions/{id}", True, True),
    ("get", "/kill-switch", True, True),
    ("post", "/kill-switch", True, True),  # enable: the read token may stop the loop
    ("post", "/kill-switch#disable", True, False),  # disable (resume): full token only
]


def _call(client: TestClient, method: str, path: str, token: str | None, action_id: str) -> int:
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    url = path.replace("{id}", action_id)
    if method == "post" and path == "/actions":
        return client.post(url, json=_body(seq=99, mode="dry-run"), headers=headers).status_code
    if method == "post" and path.startswith("/kill-switch"):
        body = {"enabled": path == "/kill-switch", "reason": "scope test", "changed_by": "test"}
        return client.post("/kill-switch", json=body, headers=headers).status_code
    return getattr(client, method)(url, headers=headers).status_code


@pytest.mark.parametrize("case", SCOPE_MATRIX, ids=[f"{m} {p}" for m, p, _, _ in SCOPE_MATRIX])
def test_token_scope_matrix(make_client: Any, auth: dict[str, str], case: tuple[Any, ...]) -> None:
    method, path, full_ok, read_ok = case
    c = make_client(read_token=READ_TOKEN)
    action_id = c.post("/actions", json=_body(mode="dry-run"), headers=auth).json()["action_id"]

    full = _call(c, method, path, TOKEN, action_id)
    read = _call(c, method, path, READ_TOKEN, action_id)
    assert (full < 400) is full_ok
    assert (read < 400) is read_ok
    if not read_ok:
        assert read == 403  # authenticated, insufficient scope
    assert _call(c, method, path, "wrong", action_id) == 401
    assert _call(c, method, path, None, action_id) == 401
    assert c.get("/health").status_code == 200


def test_read_token_cannot_execute_or_roll_back(make_client: Any, auth: dict[str, str], cluster: Any) -> None:
    c = make_client(read_token=READ_TOKEN)
    read = {"Authorization": f"Bearer {READ_TOKEN}"}
    assert c.post("/actions", json=_body(), headers=read).status_code == 403
    assert cluster.calls == []  # nothing recorded, nothing read or written
    rec = c.post("/actions", json=_body(), headers=auth).json()
    n = len(cluster.writes)
    assert c.post(f"/actions/{rec['action_id']}/rollback", headers=read).status_code == 403
    assert len(cluster.writes) == n
    assert c.get(f"/actions/{rec['action_id']}", headers=read).json()["state"] == "done"


def test_without_read_token_reads_accept_only_full_token(make_client: Any, auth: dict[str, str]) -> None:
    c = make_client()  # ACTUATOR_READ_TOKEN unset
    assert c.get("/actions", headers=auth).status_code == 200
    assert c.get("/actions", headers={"Authorization": f"Bearer {READ_TOKEN}"}).status_code == 401
    assert c.get("/actions", headers={"Authorization": "Bearer "}).status_code == 401


def test_empty_read_token_never_matches(make_client: Any) -> None:
    c = make_client(read_token="")
    assert c.get("/kill-switch", headers={"Authorization": "Bearer "}).status_code == 401
