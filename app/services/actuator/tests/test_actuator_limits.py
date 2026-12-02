"""Defence in depth in the actuator itself: per-incident N_max, target allowlist, kill-switch scopes,
`/health` identity fields."""

from __future__ import annotations

import importlib.metadata
from pathlib import Path
from typing import Any

import yaml
from fastapi.testclient import TestClient

from rcagent_actuator import ERR_N_MAX, ERR_TARGET
from rcagent_actuator.actions.traffic import PROXY_DEPLOYMENT
from rcagent_actuator.app import APP_VERSION, package_version
from rcagent_actuator.state import ActionStore
from rcagent_core.catalog import ACTIONABLE
from rcagent_core.policy import PolicyConfig

READ_TOKEN = "read-token"  # noqa: S105


def _body(seq: int, incident: str = "inc-1", **kw: Any) -> dict[str, Any]:
    return {"incident_id": incident, "seq": seq, "action": "restart_pod", "target": "cartservice", **kw}


def _fill(client: TestClient, auth: dict[str, str], n: int, incident: str = "inc-1") -> None:
    for seq in range(1, n + 1):
        assert client.post("/actions", json=_body(seq, incident), headers=auth).json()["state"] == "done"


# ---------------------------------------------------------------------------- N_max


def test_n_max_refuses_after_n_max_executed_actions(
    client: TestClient, auth: dict[str, str], cluster: Any, policy: PolicyConfig, store: ActionStore
) -> None:
    _fill(client, auth, policy.n_max)
    cluster.calls.clear()

    r = client.post("/actions", json=_body(policy.n_max + 1), headers=auth)

    assert r.status_code == 201
    rec = r.json()
    assert rec["state"] == "refused"
    assert rec["error"].startswith(ERR_N_MAX)
    assert f"N_max = {policy.n_max}" in rec["error"]
    assert rec["before"] == {}
    assert cluster.calls == []  # refused before any cluster read
    assert [e.to_state for e in store.audit(rec["action_id"])] == ["requested", "refused"]


def test_n_max_counts_failed_and_rolled_back(
    client: TestClient, auth: dict[str, str], cluster: Any, policy: PolicyConfig
) -> None:
    assert policy.n_max >= 3
    done = client.post("/actions", json=_body(1, action="scale_up"), headers=auth).json()
    assert client.post(f"/actions/{done['action_id']}/rollback", headers=auth).status_code == 200
    # invalid live action: before recorded, then failed by validate (traffic_limit only on frontend)
    failed = client.post(
        "/actions", json=_body(2, action="traffic_limit", target="cartservice"), headers=auth
    ).json()
    assert failed["state"] == "failed"
    for seq in range(3, policy.n_max + 1):
        assert client.post("/actions", json=_body(seq), headers=auth).json()["state"] == "done"
    rec = client.post("/actions", json=_body(policy.n_max + 1), headers=auth).json()
    assert rec["state"] == "refused" and rec["error"].startswith(ERR_N_MAX)


def test_n_max_is_per_incident(client: TestClient, auth: dict[str, str], policy: PolicyConfig) -> None:
    _fill(client, auth, policy.n_max, incident="inc-1")
    rec = client.post("/actions", json=_body(1, incident="inc-2"), headers=auth).json()
    assert rec["state"] == "done"


def test_refused_actions_are_not_counted(
    client: TestClient, auth: dict[str, str], policy: PolicyConfig
) -> None:
    _fill(client, auth, policy.n_max)
    for seq in range(policy.n_max + 1, policy.n_max + 4):
        assert client.post("/actions", json=_body(seq), headers=auth).json()["state"] == "refused"
    # still exactly n_max executed: the count did not grow with the refusals
    assert client.app.state.actuator.store.count_executed("inc-1") == policy.n_max  # type: ignore[attr-defined]


def test_dry_run_is_neither_counted_nor_refused(
    client: TestClient, auth: dict[str, str], cluster: Any, policy: PolicyConfig
) -> None:
    for seq in range(1, policy.n_max + 2):  # more dry-runs than N_max: none refused
        rec = client.post("/actions", json=_body(seq, mode="dry-run"), headers=auth).json()
        assert rec["state"] == "done" and rec["dry_run"] is True
    # a dry-run request that failed validation is not counted either
    bad = _body(100, mode="dry-run", action="traffic_limit")
    assert client.post("/actions", json=bad, headers=auth).json()["state"] == "failed"
    assert cluster.writes == []
    for seq in range(200, 200 + policy.n_max):
        assert client.post("/actions", json=_body(seq), headers=auth).json()["state"] == "done"
    # N_max reached: live refused, dry-run still allowed
    assert client.post("/actions", json=_body(300), headers=auth).json()["state"] == "refused"
    dry = client.post("/actions", json=_body(301, mode="dry-run"), headers=auth).json()
    assert dry["state"] == "done" and dry["dry_run"] is True


def test_dry_run_only_is_not_refused(make_client: Any, auth: dict[str, str], policy: PolicyConfig) -> None:
    c = make_client(dry_run_only=True)
    for seq in range(1, policy.n_max + 2):
        rec = c.post("/actions", json=_body(seq), headers=auth).json()
        assert rec["state"] == "done" and rec["dry_run"] is True


def test_replay_of_existing_seq_is_unaffected(
    client: TestClient, auth: dict[str, str], cluster: Any, policy: PolicyConfig
) -> None:
    _fill(client, auth, policy.n_max)
    first = client.get("/actions?incident_id=inc-1", headers=auth).json()
    n_writes = len(cluster.writes)
    for rec in first:  # every executed seq replays to its stored record, not to a refusal
        r = client.post("/actions", json=_body(rec["seq"]), headers=auth)
        assert r.status_code == 200
        assert r.json() == rec
    assert len(cluster.writes) == n_writes
    refused = client.post("/actions", json=_body(policy.n_max + 1), headers=auth).json()
    again = client.post("/actions", json=_body(policy.n_max + 1), headers=auth)
    assert again.status_code == 200 and again.json() == refused


# ---------------------------------------------------------------------------- target allowlist


def test_non_actionable_target_is_refused_without_cluster_calls(
    client: TestClient, auth: dict[str, str], cluster: Any
) -> None:
    for i, target in enumerate(("frontend-proxy", "loadgenerator", "kube-dns", "")):
        rec = client.post("/actions", json=_body(i + 1, target=target), headers=auth).json()
        assert rec["state"] == "refused", target
        assert rec["error"].startswith(ERR_TARGET)
    assert cluster.calls == []


# ---------------------------------------------------------------------------- kill-switch scopes


def test_read_token_may_enable_but_not_disable_kill_switch(make_client: Any, auth: dict[str, str]) -> None:
    c = make_client(read_token=READ_TOKEN)
    read = {"Authorization": f"Bearer {READ_TOKEN}"}
    on = {"enabled": True, "reason": "ui stop", "changed_by": "ui"}
    off = {"enabled": False, "reason": "resume", "changed_by": "ui"}

    r = c.post("/kill-switch", json=on, headers=read)
    assert r.status_code == 200 and r.json()["enabled"] is True

    r = c.post("/kill-switch", json=off, headers=read)
    assert r.status_code == 403
    assert c.get("/kill-switch", headers=read).json()["enabled"] is True  # unchanged

    r = c.post("/kill-switch", json=off, headers=auth)
    assert r.status_code == 200 and r.json()["enabled"] is False


def test_kill_switch_post_without_token_is_401(make_client: Any) -> None:
    c = make_client(read_token=READ_TOKEN)
    off = {"enabled": False, "reason": "", "changed_by": "x"}
    assert c.post("/kill-switch", json=off).status_code == 401
    assert c.post("/kill-switch", json=off, headers={"Authorization": "Bearer wrong"}).status_code == 401


# ---------------------------------------------------------------------------- /health


def test_health_reports_policy_digest_and_version(client: TestClient, policy: PolicyConfig) -> None:
    body = client.get("/health").json()
    assert body["policy_digest"] == policy.digest()
    assert len(body["policy_digest"]) == 64
    assert body["version"] == package_version()
    assert body["version"]


def test_health_identity_present_when_db_down(
    client: TestClient, policy: PolicyConfig, monkeypatch: Any
) -> None:
    store = client.app.state.actuator.store  # type: ignore[attr-defined]
    monkeypatch.setattr(store, "ping", lambda: False)
    r = client.get("/health")
    assert r.status_code == 503
    body = r.json()
    assert body["db"] is False
    assert body["policy_digest"] == policy.digest()
    assert body["version"]


def test_package_version_falls_back_to_app_version(monkeypatch: Any) -> None:
    def missing(_: str) -> str:
        raise importlib.metadata.PackageNotFoundError

    monkeypatch.setattr(importlib.metadata, "version", missing)
    assert package_version() == APP_VERSION


# ---------------------------------------------------------------------------- RBAC matches the allowlist

RBAC_PATH = Path(__file__).resolve().parents[3] / "infra" / "manifests" / "rbac" / "rbac.yaml"


def test_actuator_role_patches_only_actionable_deployments() -> None:
    docs = [d for d in yaml.safe_load_all(RBAC_PATH.read_text()) if d]
    [role] = [d for d in docs if d["kind"] == "Role" and d["metadata"]["name"] == "rcagent-actuator-rw"]
    deploy_rules = [r for r in role["rules"] if "deployments" in r["resources"]]
    writes = [r for r in deploy_rules if set(r["verbs"]) - {"get", "list", "watch"}]
    assert len(writes) == 1
    assert writes[0]["verbs"] == ["patch"]
    assert set(writes[0]["resourceNames"]) == {*ACTIONABLE, PROXY_DEPLOYMENT}
    assert "loadgenerator" not in writes[0]["resourceNames"]
