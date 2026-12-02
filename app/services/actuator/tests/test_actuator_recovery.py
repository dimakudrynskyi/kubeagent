"""Crash recovery at startup: every interrupted row is closed exactly once, never re-executed."""

from __future__ import annotations

from typing import Any

from rcagent_actuator.recovery import (
    ERR_BEFORE_EXECUTION,
    ERR_NOT_RECORDED,
    ERR_PARTIAL_NO_UNDO,
    ERR_RECOVERED,
    ERR_UNCHANGED,
    recover,
)
from rcagent_actuator.state import ActionStore
from rcagent_core.schemas import ActionRequest


def _req(action: str, target: str, seq: int = 1, **params: Any) -> ActionRequest:
    return ActionRequest.model_validate(
        {"incident_id": "inc-r", "seq": seq, "action": action, "target": target, "params": params}
    )


def _states(store: ActionStore, action_id: str) -> list[tuple[str | None, str]]:
    return [(e.from_state, e.to_state) for e in store.audit(action_id)]


def test_executing_and_cluster_matches_after_is_done(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    rec = interrupted(_req("scale_up", "frontend"))
    cluster.scale("frontend", 2)  # the write happened, the process died before persisting `done`
    cluster.calls.clear()

    [out] = recover(store, actions)

    assert out.state == "done"
    assert out.error is None
    assert out.after["replicas"] == 2
    assert cluster.writes == []  # never re-executed
    assert _states(store, rec.action_id)[-1] == ("executing", "done")


def test_executing_and_cluster_matches_before_is_failed_unchanged(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    rec = interrupted(_req("rollback_deployment", "checkoutservice"))  # died before the patch

    [out] = recover(store, actions)

    assert out.state == "failed"
    assert out.error == ERR_UNCHANGED
    assert cluster.writes == []
    assert _states(store, rec.action_id)[-1] == ("executing", "failed")


def test_executing_partial_state_is_undone(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    rec = interrupted(_req("traffic_limit", "frontend"))
    # died after patching the ConfigMap, before restarting the proxy: neither before nor after
    cluster.patch_configmap("frontend-proxy-config", {"rate_limit_rps": "3"})
    cluster.calls.clear()

    [out] = recover(store, actions)

    assert out.state == "rolled_back"
    assert out.error == ERR_RECOVERED
    assert cluster.configmaps["frontend-proxy-config"]["rate_limit_rps"] == "100000"
    assert [m for m, _ in cluster.writes] == ["patch_configmap", "rollout_restart"]
    rb = store.get_rollback(rec.action_id)
    assert rb is not None and rb.restored is True
    audit = store.audit(rec.action_id)
    assert [e.to_state for e in audit][-2:] == ["rollback_started", "rolled_back"]


def test_executing_partial_state_without_undo_is_failed(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    rec = interrupted(_req("restart_pod", "cartservice"))
    cluster.delete_pod(rec.before["pods"][0])  # one of two pods replaced, then the crash
    cluster.calls.clear()

    [out] = recover(store, actions)

    assert out.state == "failed"
    assert out.error == ERR_PARTIAL_NO_UNDO
    assert cluster.writes == []


def test_before_recorded_row_is_failed(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    rec = interrupted(_req("scale_up", "frontend"), state="before_recorded")
    cluster.calls.clear()

    [out] = recover(store, actions)

    assert out.state == "failed"
    assert out.error == ERR_BEFORE_EXECUTION
    assert cluster.calls == []  # the cluster is not even consulted
    assert _states(store, rec.action_id)[-1] == ("before_recorded", "failed")


def test_recovery_is_idempotent(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    interrupted(_req("scale_up", "frontend", seq=1))
    interrupted(_req("scale_up", "cartservice", seq=2), state="before_recorded")
    assert len(recover(store, actions)) == 2
    n_audit = len(store.audit())
    cluster.calls.clear()

    assert recover(store, actions) == []
    assert len(store.audit()) == n_audit
    assert cluster.calls == []


def test_unreachable_cluster_leaves_row_open(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    rec = interrupted(_req("scale_up", "frontend"))
    cluster.fail_on["deployment_state"] = ConnectionError("api server unreachable")

    assert recover(store, actions) == []
    assert store.get(rec.action_id).state == "executing"  # type: ignore[union-attr]
    assert [r.state for r in recover(store, actions)] == ["failed"]  # retried on the next start


def test_startup_runs_recovery(make_client: Any, store: ActionStore, interrupted: Any) -> None:
    rec = interrupted(_req("scale_up", "frontend"), state="before_recorded")
    make_client()
    assert store.get(rec.action_id).state == "failed"  # type: ignore[union-attr]


def test_requested_row_is_refused(store: ActionStore, cluster: Any, actions: dict[str, Any]) -> None:
    rec = store.insert(_req("scale_up", "frontend"))  # died before "before" was recorded

    [out] = recover(store, actions)

    assert out.state == "refused"
    assert out.error == ERR_NOT_RECORDED
    assert out.error.startswith("before_unavailable:")
    assert cluster.calls == []
    assert _states(store, rec.action_id)[-1] == ("requested", "refused")


def _done_scale(store: ActionStore, cluster: Any, interrupted: Any) -> Any:
    rec = interrupted(_req("scale_up", "frontend"))
    cluster.scale("frontend", 2)
    rec = store.transition(rec.action_id, "executing", "done", after={"replicas": 2})
    store.audit_event(rec.action_id, "rollback", "rollback_started", {"from_state": "done"})
    cluster.calls.clear()
    return rec


def test_interrupted_rollback_is_finished_on_startup(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    rec = _done_scale(store, cluster, interrupted)  # died after `rollback_started`, before the undo

    [out] = recover(store, actions)

    assert out.state == "rolled_back"
    assert cluster.deployments["frontend"]["replicas"] == 1
    rb = store.get_rollback(rec.action_id)
    assert rb is not None and rb.restored is True and rb.after["replicas"] == 1
    assert [e.to_state for e in store.audit(rec.action_id)][-2:] == ["rollback_resumed", "rolled_back"]
    assert recover(store, actions) == []  # closed


def test_interrupted_rollback_after_its_write_makes_no_write(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    rec = _done_scale(store, cluster, interrupted)
    cluster.scale("frontend", 1)  # the undo write landed, the process died before storing the record
    cluster.calls.clear()

    [out] = recover(store, actions)

    assert out.state == "rolled_back"
    assert cluster.writes == []
    rb = store.get_rollback(rec.action_id)
    assert rb is not None and rb.restored is True and rb.after == {"note": "already at before"}


def test_rollback_endpoint_after_interrupted_rollback_is_consistent(
    store: ActionStore, cluster: Any, interrupted: Any, make_client: Any
) -> None:
    rec = _done_scale(store, cluster, interrupted)
    client = make_client()  # startup recovery finishes the rollback
    r = client.post(f"/actions/{rec.action_id}/rollback", headers={"Authorization": "Bearer test-token"})
    assert r.status_code == 200
    assert r.json()["restored"] is True
    assert [m for m, _ in cluster.writes] == ["scale"]  # undone exactly once


def test_traffic_rollback_crash_after_configmap_restore_still_restarts_proxy(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    rec = interrupted(_req("traffic_limit", "frontend"))
    after = actions["traffic_limit"].execute("frontend", {}, rec.before)  # limit 3 applied, proxy restarted
    rec = store.transition(rec.action_id, "executing", "done", after=after)
    # POST /rollback: audited, ConfigMap restored, then the process died before the proxy restart
    store.audit_event(rec.action_id, "rollback", "rollback_started", {"from_state": "done"})
    cluster.patch_configmap("frontend-proxy-config", {"rate_limit_rps": "100000"})
    proxy_restarted_at = cluster.deployment_state("frontend-proxy")["restarted_at"]
    cluster.calls.clear()
    assert actions["traffic_limit"].matches_before("frontend", rec.before)  # ConfigMap alone looks restored
    assert not actions["traffic_limit"].untouched("frontend", rec.before)  # ... but Envoy still runs rps 3

    [out] = recover(store, actions)

    assert out.state == "rolled_back"
    assert [m for m, _ in cluster.writes] == ["patch_configmap", "rollout_restart"]
    assert cluster.deployment_state("frontend-proxy")["restarted_at"] != proxy_restarted_at
    rb = store.get_rollback(rec.action_id)
    assert rb is not None and rb.restored is True and rb.after["rate_limit_rps"] == "100000"


def test_executing_with_started_undo_finishes_the_undo(
    store: ActionStore, cluster: Any, actions: dict[str, Any], interrupted: Any
) -> None:
    rec = interrupted(_req("scale_up", "frontend"))
    cluster.scale("frontend", 2)  # looks like the action's target state ...
    # ... but a previous recovery had judged it partial and started an undo before dying
    store.audit_event(rec.action_id, "rollback", "rollback_started", {"reason": ERR_RECOVERED})
    cluster.calls.clear()

    [out] = recover(store, actions)

    assert out.state == "rolled_back"
    assert cluster.deployments["frontend"]["replicas"] == 1
    assert [e.to_state for e in store.audit(rec.action_id)][-2:] == ["rollback_resumed", "rolled_back"]
