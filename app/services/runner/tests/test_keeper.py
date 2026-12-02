"""FaultKeeper re-injects a chaos fault when the target's pods change (ADR-007)."""

from __future__ import annotations

from rcagent_runner.keeper import FaultKeeper


class Pods:
    def __init__(self) -> None:
        self.current = {"cartservice-a-11111"}

    def pod_signatures(self, service: str) -> set[str]:
        return set(self.current)


class Fault:
    def __init__(self, fail: bool = False) -> None:
        self.calls = 0
        self.fail = fail

    def reinject(self, pods: list[str] | None = None) -> str | None:
        self.calls += 1
        if self.fail:
            raise RuntimeError("chaos api down")
        return f"StressChaos/rc-r{self.calls}"


def test_no_change_no_reinject() -> None:
    pods, fault = Pods(), Fault()
    k = FaultKeeper(fault, pods, "cartservice", sleep=lambda s: None)
    k._known = pods.pod_signatures("cartservice")
    k.arm()
    assert k.check_once() is False
    assert fault.calls == 0 and k.events == []


def test_new_pod_triggers_single_reinject() -> None:
    pods, fault = Pods(), Fault()
    k = FaultKeeper(fault, pods, "cartservice", sleep=lambda s: None)
    k._known = pods.pod_signatures("cartservice")
    pods.current = {"cartservice-a-22222"}  # old pod gone, new pod up
    assert k.check_once() is True
    assert fault.calls == 1
    assert [e.kind for e in k.events] == ["pods_changed", "reinjected"]
    assert k.events[0].detail == {"new": ["cartservice-a-22222"], "gone": ["cartservice-a-11111"]}
    assert k.events[1].detail["chaos_object"] == "StressChaos/rc-r1"
    assert k.check_once() is False  # stable again


def test_reinject_failure_is_recorded_and_watching_continues() -> None:
    pods, fault = Pods(), Fault(fail=True)
    k = FaultKeeper(fault, pods, "cartservice", sleep=lambda s: None)
    k._known = pods.pod_signatures("cartservice")
    pods.current = {"cartservice-a-33333"}
    assert k.check_once() is True
    assert [e.kind for e in k.events] == ["pods_changed", "error"]
    assert "chaos api down" in k.events[1].detail["error"]


def test_restart_during_injection_is_caught_after_arm() -> None:
    """Reference taken before injection; a restart that happens while injecting is re-injected once armed."""
    pods, fault = Pods(), Fault()
    k = FaultKeeper(fault, pods, "cartservice", sleep=lambda s: None)
    k.start()  # reference = cartservice-a-11111
    pods.current = {"cartservice-a-11111#1"}  # OOM restart while the chaos object was still being applied
    assert fault.calls == 0  # not armed yet → no action
    k.arm()
    assert k.check_once() is True and fault.calls == 1
    k.stop()


class BoundFault:
    def __init__(self) -> None:
        self.bound: list[list[str] | None] = []

    def reinject(self, pods: list[str] | None = None) -> str | None:
        self.bound.append(pods)
        return f"StressChaos/rc-r{len(self.bound)}"


def test_freeze_keeps_in_place_restarts_but_ignores_new_pods() -> None:
    """ADR-023: after the freeze the fault stays bound to the pods that existed at remediation start."""
    pods, fault = Pods(), BoundFault()
    pods.current = {"cartservice-a-11111#0"}
    k = FaultKeeper(fault, pods, "cartservice", sleep=lambda s: None)
    k.start()
    k.arm()
    # before the freeze: a new pod is re-injected by label (no pod list)
    pods.current = {"cartservice-a-22222#0"}
    assert k.check_once() is True and fault.bound == [None]
    assert k.freeze() == ["cartservice-a-22222"]
    # scale_up adds a pod: recorded, not re-injected
    pods.current = {"cartservice-a-22222#0", "cartservice-a-33333#0"}
    assert k.check_once() is True and fault.bound == [None]
    changed = [e for e in k.events if e.kind == "pods_changed"][-1]
    assert changed.detail["ignored"] == ["cartservice-a-33333"] and changed.detail["frozen"] is True
    # the frozen pod OOM-restarts in place: re-injected into exactly that pod
    pods.current = {"cartservice-a-22222#1", "cartservice-a-33333#0"}
    assert k.check_once() is True and fault.bound == [None, ["cartservice-a-22222"]]
    reinjected = [e for e in k.events if e.kind == "reinjected"][-1]
    assert reinjected.detail["bound_to"] == ["cartservice-a-22222"]
    # restart_pod replaces the frozen pod: the new pod is never re-injected (the fault is cured)
    pods.current = {"cartservice-a-44444#0", "cartservice-a-33333#0"}
    assert k.check_once() is True and len(fault.bound) == 2
    # the new pod restarting in place is not re-injected either
    pods.current = {"cartservice-a-44444#1", "cartservice-a-33333#0"}
    assert k.check_once() is True and len(fault.bound) == 2
    assert [e.kind for e in k.events].count("frozen") == 1
    k.stop()


def test_freeze_waits_for_a_reinjection_in_progress() -> None:
    """I1: a re-injection decided before the freeze completes first; the freeze then includes its pod,
    and a pod created later is never re-injected."""
    import threading  # noqa: PLC0415

    pods = Pods()
    pods.current = {"cartservice-a-11111#0"}
    entered, release = threading.Event(), threading.Event()

    class SlowFault:
        def __init__(self) -> None:
            self.bound: list[list[str] | None] = []

        def reinject(self, pods: list[str] | None = None) -> str | None:
            entered.set()
            release.wait(5)
            self.bound.append(pods)
            return "StressChaos/rc-slow"

    fault = SlowFault()
    k = FaultKeeper(fault, pods, "cartservice", sleep=lambda s: None)
    k._known = pods.pod_signatures("cartservice")
    k.arm()
    pods.current = {"cartservice-a-22222#0"}  # replaced before remediation
    checker = threading.Thread(target=k.check_once)
    checker.start()
    assert entered.wait(5)
    frozen: list[list[str]] = []
    freezer = threading.Thread(target=lambda: frozen.append(k.freeze()))
    freezer.start()
    freezer.join(0.2)
    assert freezer.is_alive() and frozen == []  # blocked by the re-injection in progress
    release.set()
    checker.join(5)
    freezer.join(5)
    assert frozen == [["cartservice-a-22222"]] and fault.bound == [None]
    kinds = [e.kind for e in k.events]
    assert kinds.index("reinjected") < kinds.index("frozen")
    pods.current = {"cartservice-a-22222#0", "cartservice-a-33333#0"}  # scale_up after the freeze
    assert k.check_once() is True and fault.bound == [None]
    pods.current = {"cartservice-a-22222#1", "cartservice-a-33333#1"}  # both restart in place
    release.set()
    assert k.check_once() is True and fault.bound == [None, ["cartservice-a-22222"]]


def test_no_reinjection_once_stopping() -> None:
    pods, fault = Pods(), BoundFault()
    pods.current = {"cartservice-a-11111#0"}
    k = FaultKeeper(fault, pods, "cartservice", sleep=lambda s: k._stop.set())  # stop arrives while settling
    k._known = pods.pod_signatures("cartservice")
    k.arm()
    pods.current = {"cartservice-a-22222#0"}
    assert k.check_once() is True
    assert fault.bound == [] and k.events[-1].kind == "skipped"


def test_bad_deploy_pod_changes_are_recorded_without_reinjection() -> None:
    from rcagent_runner.faults.deploy import BadDeployFault  # noqa: PLC0415

    class NotManaged(Fault):
        keeper_managed = BadDeployFault.keeper_managed

    pods, fault = Pods(), NotManaged()
    k = FaultKeeper(fault, pods, "cartservice", sleep=lambda s: None)
    k._known = pods.pod_signatures("cartservice")
    k.arm()
    pods.current = {"cartservice-a-11111#1"}  # restart in place under the bad env
    assert k.check_once() is True
    assert fault.calls == 0 and [e.kind for e in k.events] == ["pods_changed"]


def test_no_reinjected_event_when_nothing_was_recreated() -> None:
    class Noop(Fault):
        def reinject(self, pods: list[str] | None = None) -> str | None:
            return None

    pods = Pods()
    k = FaultKeeper(Noop(), pods, "cartservice", sleep=lambda s: None)
    k._known = pods.pod_signatures("cartservice")
    k.arm()
    pods.current = {"cartservice-a-22222"}
    assert k.check_once() is True and [e.kind for e in k.events] == ["pods_changed"]
