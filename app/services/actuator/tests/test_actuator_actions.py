"""Each action's before / execute / undo / matches_* on the in-memory cluster."""

from __future__ import annotations

from typing import Any

import pytest

from rcagent_actuator.actions import ACTIONS, ActionError, ActionInterruptedError
from rcagent_actuator.k8s import RolloutError


def test_registry_covers_the_vocabulary() -> None:
    assert set(ACTIONS) == {"restart_pod", "rollback_deployment", "scale_up", "traffic_limit"}


# ---------------------------------------------------------------------------- restart_pod


def test_restart_replaces_every_pod_one_at_a_time(cluster: Any, actions: dict[str, Any]) -> None:
    a = actions["restart_pod"]
    before = a.record_before("cartservice", {})
    assert len(before["pods"]) == 2
    assert a.undo_spec(before) is None
    assert a.matches_before("cartservice", before)

    after = a.execute("cartservice", {}, before)

    assert set(after["pods"]).isdisjoint(before["pods"])
    assert len(after["pods"]) == 2
    assert after["revision"] == before["revision"]  # same template, no new rollout
    # delete, wait, delete, wait: never two pods down at once
    seq = [(m, args[0]) for m, args in cluster.calls if m in ("delete_pod", "wait_ready")]
    assert seq == [
        ("delete_pod", before["pods"][0]),
        ("wait_ready", "cartservice"),
        ("delete_pod", before["pods"][1]),
        ("wait_ready", "cartservice"),
    ]
    waits = [args for m, args in cluster.calls if m == "wait_ready"]
    assert waits[0][1] == 120 and waits[0][2] == (before["pods"][0],)
    assert a.matches_after("cartservice", {}, before)
    assert not a.matches_before("cartservice", before)


# ---------------------------------------------------------------------------- rollback_deployment


def test_rollback_and_roll_forward_restore_image_and_env(cluster: Any, actions: dict[str, Any]) -> None:
    cluster.deploy("checkoutservice", image="checkoutservice:v2-bad")  # revision 3
    a = actions["rollback_deployment"]
    before = a.record_before("checkoutservice", {})
    assert before["revision"] == 3
    assert before["images"] == {"server": "checkoutservice:v2-bad"}
    assert [r["revision"] for r in before["replicasets"]] == [1, 2, 3]
    spec = a.undo_spec(before)
    assert spec == {
        "op": "roll_forward",
        "replicaset": before["replicaset"],
        "revision": 3,
        "template_digest": before["template_digest"],
    }

    after = a.execute("checkoutservice", {}, before)

    # previous revision (2) re-adopted under a new number, like `kubectl rollout undo`
    assert after["revision"] == 4
    assert after["images"] == {"server": "checkoutservice:v1"}
    assert after["env"] == {"server": {"EXTRA_LATENCY": "500ms"}}
    assert a.matches_after("checkoutservice", {}, before)
    assert not a.matches_before("checkoutservice", before)

    undone = a.undo("checkoutservice", before, after)

    assert undone["images"] == before["images"]
    assert undone["env"] == before["env"]
    assert cluster.image("checkoutservice") == "checkoutservice:v2-bad"
    assert a.matches_before("checkoutservice", before)


def test_rollback_to_explicit_revision_removes_env(cluster: Any, actions: dict[str, Any]) -> None:
    a = actions["rollback_deployment"]
    before = a.record_before("checkoutservice", {})
    assert before["env"] == {"server": {"EXTRA_LATENCY": "500ms"}}
    after = a.execute("checkoutservice", {"to_revision": 1}, before)
    assert after["env"] == {"server": {}}
    assert after["replicaset"] == before["replicasets"][0]["name"]


def test_rollback_without_previous_revision_fails_before_writing(
    cluster: Any, actions: dict[str, Any]
) -> None:
    a = actions["rollback_deployment"]
    before = a.record_before("frontend", {})
    with pytest.raises(ActionError, match="no previous revision"):
        a.validate("frontend", {}, before)
    with pytest.raises(ActionError, match="no previous revision"):
        a.execute("frontend", {}, before)
    with pytest.raises(ActionError, match="no ReplicaSet with revision 7"):
        a.execute("checkoutservice", {"to_revision": 7}, a.record_before("checkoutservice", {}))
    assert cluster.writes == []
    assert not a.matches_after("frontend", {}, before)


# ---------------------------------------------------------------------------- scale_up


def test_scale_up_and_undo(cluster: Any, actions: dict[str, Any]) -> None:
    a = actions["scale_up"]
    before = a.record_before("frontend", {})
    assert before["replicas"] == 1
    assert a.undo_spec(before) == {"op": "scale_to_before", "replicas": 1}
    after = a.execute("frontend", {}, before)
    assert after["replicas"] == 2
    assert ("scale", ("frontend", 2)) in cluster.writes
    assert a.matches_after("frontend", {}, before)
    a.undo("frontend", before, after)
    assert cluster.deployments["frontend"]["replicas"] == 1
    assert a.matches_before("frontend", before)


def test_scale_up_succeeds_while_an_old_pod_crash_loops(cluster: Any, actions: dict[str, Any]) -> None:
    """smoke2 (ADR-026): the old pod is in an OOM crash loop (fault bound to the pod): the Deployment
    never becomes Ready, but the added replica is, so the action is done; the undo scales back and
    the controller removes the not-Ready pod first."""
    cluster.scale("cartservice", 1)
    (old,) = cluster.deployment_state("cartservice")["pods"]
    cluster.not_ready.add(old)
    a = actions["scale_up"]
    before = a.record_before("cartservice", {"delta": 1})
    assert before == {"replicas": 1, "ready_replicas": 0, "pods": [old]}

    after = a.execute("cartservice", {"delta": 1}, before)

    assert after["replicas"] == 2 and after["ready_replicas"] == 1
    (new,) = after["new_ready_pods"]
    assert new != old
    assert ("wait_pods_ready", ("cartservice", 1, 180, (old,))) in cluster.calls
    assert not any(m == "wait_ready" for m, _ in cluster.calls)
    with pytest.raises(RolloutError):  # the whole-Deployment criterion would have failed
        cluster.wait_ready("cartservice", 180)
    assert a.matches_after("cartservice", {"delta": 1}, before)

    a.undo("cartservice", before, after)
    assert cluster.deployment_state("cartservice")["pods"] == [new]  # the crash-looping pod went
    assert a.matches_before("cartservice", before)


def test_scale_up_fails_when_the_added_pod_is_not_ready(cluster: Any, actions: dict[str, Any]) -> None:
    cluster.scale("cartservice", 1)
    cluster.not_ready.update(cluster.deployment_state("cartservice")["pods"])

    def new_pods_crash(args: tuple[Any, ...]) -> None:  # the new replica crash-loops too
        cluster.not_ready.update(cluster.deployment_state("cartservice")["pods"])

    cluster.hooks["wait_pods_ready"] = new_pods_crash
    a = actions["scale_up"]
    before = a.record_before("cartservice", {})
    with pytest.raises(RolloutError, match="1 new pod"):
        a.execute("cartservice", {}, before)
    assert cluster.deployments["cartservice"]["replicas"] == 2  # the write happened: undo applies


def test_scale_up_before_without_pods_counts_ready_pods(cluster: Any, actions: dict[str, Any]) -> None:
    """A "before" recorded before ADR-026 has no `pods`: Ready pods ≥ before.ready_replicas + added."""
    a = actions["scale_up"]
    before = {"replicas": 2, "ready_replicas": 2}  # cartservice
    after = a.execute("cartservice", {}, before)
    assert after["replicas"] == 3 and len(after["new_ready_pods"]) == 3
    assert ("wait_pods_ready", ("cartservice", 3, 180, ())) in cluster.calls


def test_scale_delta_is_capped_by_max_replicas(cluster: Any, actions: dict[str, Any]) -> None:
    a = actions["scale_up"]
    before = a.record_before("cartservice", {"delta": 5})  # 2 replicas, cap 3
    after = a.execute("cartservice", {"delta": 5}, before)
    assert after["replicas"] == 3


def test_scale_at_cap_fails_without_k8s_write(cluster: Any, actions: dict[str, Any]) -> None:
    cluster.scale("cartservice", 3)
    cluster.calls.clear()
    a = actions["scale_up"]
    before = a.record_before("cartservice", {})
    with pytest.raises(ActionError, match="max_replicas reached"):
        a.validate("cartservice", {}, before)
    with pytest.raises(ActionError, match="max_replicas reached"):
        a.execute("cartservice", {}, before)
    assert cluster.writes == []


def test_scale_rejects_bad_delta(actions: dict[str, Any]) -> None:
    a = actions["scale_up"]
    before = a.record_before("frontend", {})
    for bad in (0, -1, "2", True):
        with pytest.raises(ActionError, match="positive integer"):
            a.execute("frontend", {"delta": bad}, before)


# ---------------------------------------------------------------------------- traffic_limit


def test_traffic_limit_sets_rps_restarts_proxy_and_undoes(cluster: Any, actions: dict[str, Any]) -> None:
    a = actions["traffic_limit"]
    before = a.record_before("frontend", {})
    assert before["rate_limit_rps"] == "100000"
    assert a.undo_spec(before) == {"op": "remove_limit", "rate_limit_rps": "100000"}
    proxy_pods = before["proxy_pods"]

    after = a.execute("frontend", {}, before)  # default rps from policy.yaml

    assert after["rate_limit_rps"] == "3"
    assert cluster.configmaps["frontend-proxy-config"]["rate_limit_rps"] == "3"
    assert set(after["proxy_pods"]).isdisjoint(proxy_pods)  # Envoy restarted to read the new value
    assert [m for m, _ in cluster.writes] == ["patch_configmap", "rollout_restart"]
    assert ("wait_ready", ("frontend-proxy", 120, ())) in cluster.calls
    assert a.matches_after("frontend", {}, before)

    undone = a.undo("frontend", before, after)

    assert undone["rate_limit_rps"] == "100000"
    assert a.matches_before("frontend", before)
    assert [m for m, _ in cluster.writes].count("rollout_restart") == 2


def test_traffic_limit_explicit_rps(cluster: Any, actions: dict[str, Any]) -> None:
    a = actions["traffic_limit"]
    before = a.record_before("frontend", {"rps": 10})
    assert a.execute("frontend", {"rps": 10}, before)["rate_limit_rps"] == "10"


def test_traffic_limit_other_target_fails_before_writing(cluster: Any, actions: dict[str, Any]) -> None:
    a = actions["traffic_limit"]
    before = a.record_before("cartservice", {})
    with pytest.raises(ActionError, match="only to 'frontend'"):
        a.validate("cartservice", {}, before)
    a.validate("frontend", {}, before)
    assert cluster.writes == []


def test_traffic_limit_needs_the_configmap_key(cluster: Any, actions: dict[str, Any]) -> None:
    del cluster.configmaps["frontend-proxy-config"]["rate_limit_rps"]
    with pytest.raises(ActionError, match="no key"):
        actions["traffic_limit"].record_before("frontend", {})


def test_rollback_to_a_revision_with_the_current_template_is_invalid(
    cluster: Any, actions: dict[str, Any]
) -> None:
    cluster.deploy("checkoutservice", env={"EXTRA_LATENCY": "0ms"})  # rev 3
    cluster.deploy("checkoutservice", env={"EXTRA_LATENCY": "500ms"})  # rev 2 re-adopted as rev 4
    a = actions["rollback_deployment"]
    before = a.record_before("checkoutservice", {})
    assert before["revision"] == 4
    with pytest.raises(ActionError, match="current template"):
        a.validate("checkoutservice", {"to_revision": 4}, before)
    a.validate("checkoutservice", {}, before)  # previous = rev 3, a different template


def test_restart_stops_between_pods_when_told(cluster: Any, actions: dict[str, Any]) -> None:
    a = actions["restart_pod"]
    before = a.record_before("cartservice", {})
    with pytest.raises(ActionInterruptedError, match=r"^kill_switch: stop \(restart stopped after 1 of 2"):
        a.execute("cartservice", {}, before, stop=lambda: "stop")
    assert [m for m, _ in cluster.writes] == ["delete_pod"]


def test_restart_without_pods_is_invalid(cluster: Any, actions: dict[str, Any]) -> None:
    cluster.scale("frontend", 0)
    a = actions["restart_pod"]
    with pytest.raises(ActionError, match="no live pods"):
        a.validate("frontend", {}, a.record_before("frontend", {}))
