"""Stand integrity (golden state), the actuator view and the cleanup undo rules."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx

from rcagent_core.schemas import GroundTruth, Scenario
from rcagent_runner.actuator import RunnerActuator, undo_candidates
from rcagent_runner.integrity import check_integrity, golden_path, load_golden, template_digest
from rcagent_runner.state import ActiveFault, ActiveFaultStore
from rcagent_runner.testing import T0, FakeActuator, action

TEMPLATE = {"metadata": {"labels": {"app": "cartservice"}}, "spec": {"containers": [{"name": "server"}]}}


def test_template_digest_ignores_restarts_and_the_hash_label() -> None:
    base = template_digest(TEMPLATE)
    restarted = json.loads(json.dumps(TEMPLATE))
    restarted["metadata"]["annotations"] = {
        "kubectl.kubernetes.io/restartedAt": "2026-10-06T10:00:00Z",
        "rcagent/restartedAt": "x",
    }
    restarted["metadata"]["labels"]["pod-template-hash"] = "abc"
    assert template_digest(restarted) == base
    patched = json.loads(json.dumps(TEMPLATE))
    patched["spec"]["containers"][0]["env"] = [{"name": "EXTRA_LATENCY", "value": "800ms"}]
    assert template_digest(patched) != base


def test_check_integrity_against_default_and_golden() -> None:
    cur = {"cartservice": {"replicas": 1, "digest": "d1"}, "frontend": {"replicas": 2, "digest": "d2"}}
    problems = check_integrity(cur, "3", None)
    assert any("frontend: replicas 2 != golden 1" in p for p in problems)
    assert any("rate_limit_rps = '3'" in p for p in problems)
    golden = {
        "deployments": {
            "cartservice": {"replicas": 1, "digest": "d0"},
            "frontend": {"replicas": 2, "digest": "d2"},
            "adservice": {"replicas": 1, "digest": "d3"},
        }
    }
    problems = check_integrity(cur, "100000", golden)
    assert problems == [
        "deployment cartservice: pod template differs from golden (d1 != d0): "
        "a rollback or env patch was left applied",
        "deployment adservice: missing (in the golden snapshot)",
    ]
    assert check_integrity(cur, "100000", {"deployments": {k: dict(v) for k, v in cur.items()}}) == []


def test_load_golden_takes_the_newest(tmp_path: Path) -> None:
    assert load_golden(tmp_path) is None
    golden_path(tmp_path, "20261006T100000Z").write_text(json.dumps({"deployments": {"a": 1}}))
    golden_path(tmp_path, "20261007T100000Z").write_text(json.dumps({"deployments": {"b": 1}}))
    found = load_golden(tmp_path)
    assert found is not None and found[1] == {"deployments": {"b": 1}}


def test_undo_candidates_rules() -> None:
    acts = [
        action("a-1", "scale_up"),
        action("a-2", "traffic_limit", state="failed"),  # failure after a write: undo recorded
        action("a-3", "traffic_limit", state="failed", undo=False),  # invalid: nothing to undo
        action("a-4", "scale_up", state="rolled_back"),
        action("a-5", "scale_up", dry_run=True),
        action("a-6", "restart_pod"),
        action("a-7", "rollback_deployment", target="productcatalogservice"),
        action("a-8", "rollback_deployment", target="frontend"),
        action("a-9", "scale_up", state="refused"),
    ]
    bad = GroundTruth(fault_type="bad_deploy", target="productcatalogservice", t_inject=T0)
    assert [a.action_id for a in undo_candidates(acts, bad)] == ["a-8", "a-2", "a-1"]
    cpu = GroundTruth(fault_type="cpu_stress", target="productcatalogservice", t_inject=T0)
    assert [a.action_id for a in undo_candidates(acts, cpu)] == ["a-8", "a-7", "a-2", "a-1"]


def test_runner_actuator_http() -> None:
    seen: list[httpx.Request] = []
    rec = action("a-1", "scale_up").model_dump(mode="json")

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        if r.method == "GET":
            return httpx.Response(200, json=[rec])
        return httpx.Response(200, json={"action_id": "a-1", "t_start": T0.isoformat(), "restored": True})

    ops = RunnerActuator("http://act", "tok", transport=httpx.MockTransport(handler))
    assert [a.action_id for a in ops.list_actions("run-1")] == ["a-1"]
    assert ops.rollback("a-1").restored
    assert seen[0].url.params["incident_id"] == "run-1"
    assert seen[1].url.path == "/actions/a-1/rollback" and seen[1].headers["authorization"] == "Bearer tok"


def test_cli_cleanup_retries_leftovers(tmp_path: Path) -> None:
    from rcagent_runner import cli  # noqa: PLC0415

    store = ActiveFaultStore(tmp_path)
    sc = Scenario(id="cpu_stress-cartservice", fault_type="cpu_stress", target="cartservice")
    store.save(ActiveFault(run_id="r1", scenario=sc, t_inject=datetime.now(UTC), leftover_actions=["a-1"]))
    deleted: list[str] = []
    chaos = SimpleNamespace(delete_run=lambda run_id: deleted.append(run_id) or [])
    rt: Any = SimpleNamespace(active=store, chaos=chaos, writer=None)
    ops = FakeActuator([action("a-1", "scale_up"), action("a-2", "traffic_limit")], fail={"a-2"})
    assert cli.undo_fault(rt, store.all()[0], ops) == ["a-2"]
    assert deleted == ["r1"]  # chaos objects of the run deleted by label
    assert ops.calls == ["a-1", "a-2"]
    (left,) = store.all()
    assert left.leftover_actions == ["a-2"]
    ops.fail.clear()
    assert cli.undo_fault(rt, left, ops) == []
    assert store.all() == []


def test_stray_chaos_objects_fail_the_integrity_check() -> None:
    cur = {"cartservice": {"replicas": 1, "digest": "d1"}}
    golden = {"deployments": {"cartservice": {"replicas": 1, "digest": "d1"}}}
    assert check_integrity(cur, "100000", golden, []) == []
    (problem,) = check_integrity(cur, "100000", golden, [("StressChaos", "rc-cpu-x-r1")])
    assert "StressChaos/rc-cpu-x-r1" in problem


class FakeCustomApi:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], dict[str, Any]] = {}
        self.fail_injection = False

    def create_namespaced_custom_object(self, body: dict[str, Any], **kw: Any) -> None:
        self.objects[(kw["plural"], body["metadata"]["name"])] = body

    def get_namespaced_custom_object(self, name: str, **kw: Any) -> dict[str, Any]:
        from kubernetes.client.rest import ApiException  # noqa: PLC0415

        if (kw["plural"], name) not in self.objects:
            raise ApiException(status=404)
        injected = "False" if self.fail_injection else "True"
        return {"status": {"conditions": [{"type": "AllInjected", "status": injected}]}}

    def delete_namespaced_custom_object(self, name: str, **kw: Any) -> None:
        self.objects.pop((kw["plural"], name), None)

    def list_namespaced_custom_object(self, label_selector: str | None = None, **kw: Any) -> dict[str, Any]:
        items = []
        for (plural, _), body in self.objects.items():
            if plural != kw["plural"]:
                continue
            key, _, value = (label_selector or "=").partition("=")
            if label_selector is None or body["metadata"]["labels"].get(key) == value:
                items.append(body)
        return {"items": items}


def test_long_run_ids_get_a_valid_unique_label_and_cleanup_deletes_by_label() -> None:
    import pytest  # noqa: PLC0415

    from rcagent_runner.chaos import ChaosClient, ChaosError, run_label  # noqa: PLC0415
    from rcagent_runner.faults.base import FaultContext  # noqa: PLC0415
    from rcagent_runner.faults.stress import CpuStressFault  # noqa: PLC0415

    long_id = "20261020T120000Z-cpu_stress-productcatalogservice-full-claude-01"
    assert len(long_id) == 64
    label = run_label(long_id)
    assert len(label) <= 63 and label[-1].isalnum() and label != run_label(long_id[:-1] + "2")
    assert run_label("short-run") == "short-run"

    api = FakeCustomApi()
    chaos = ChaosClient.__new__(ChaosClient)
    chaos.api = api  # type: ignore[assignment]
    chaos.namespace = "boutique"
    sc = Scenario(
        id="cpu_stress-productcatalogservice",
        fault_type="cpu_stress",
        target="productcatalogservice",
        params={"stressors": {"cpu": {"workers": 1, "load": 100}}},
    )
    fault = CpuStressFault(sc, FaultContext(chaos, None, None))  # type: ignore[arg-type]
    fault.inject(long_id)
    fault.reinject(["pc-a"])
    fault.reinject(["pc-a"])
    (body,) = [b for (_, n), b in api.objects.items() if n == fault.name]
    assert body["metadata"]["labels"]["rcagent.kpi/run-id"] == label
    assert body["metadata"]["annotations"]["rcagent.kpi/run-id"] == long_id
    # a half-failed re-injection leaves an object the fault no longer names
    api.objects[("stresschaos", "rc-orphan")] = {
        "metadata": {"name": "rc-orphan", "labels": {"rcagent.kpi/run-id": label}}
    }
    api.objects[("stresschaos", "other-run")] = {
        "metadata": {"name": "other-run", "labels": {"rcagent.kpi/run-id": "x"}}
    }
    fault.cleanup()
    assert list(api.objects) == [("stresschaos", "other-run")]

    # wait_injected times out: the object exists, cleanup (attempted) removes it by label
    api.fail_injection = True
    failing = CpuStressFault(sc, FaultContext(chaos, None, None))  # type: ignore[arg-type]
    chaos.wait_injected = lambda kind, name, timeout_s=90: (_ for _ in ()).throw(ChaosError("timeout"))  # type: ignore[method-assign]
    with pytest.raises(ChaosError):
        failing.inject("run-2")
    failing.cleanup()
    assert list(api.objects) == [("stresschaos", "other-run")]
