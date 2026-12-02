"""K8sWriter.set_env must be able to remove a variable (regression for the EXTRA_LATENCY leftover)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from kubernetes import client

from rcagent_runner.k8s_rw import K8sWriter


class FakeApps:
    def __init__(self, env: list[client.V1EnvVar]) -> None:
        self.env = env
        self.patches: list[Any] = []

    def read_namespaced_deployment(self, name: str, namespace: str, **_: Any) -> Any:
        container = SimpleNamespace(name="server", env=self.env, image="img", resources=None)
        status = SimpleNamespace(
            observed_generation=1, updated_replicas=1, ready_replicas=1, replicas=1, conditions=[]
        )
        return SimpleNamespace(
            metadata=SimpleNamespace(annotations={"deployment.kubernetes.io/revision": "7"}, generation=1),
            spec=SimpleNamespace(
                replicas=1, template=SimpleNamespace(spec=SimpleNamespace(containers=[container]))
            ),
            status=status,
        )

    def patch_namespaced_deployment(self, name: str, namespace: str, body: Any, **_: Any) -> None:
        self.patches.append(body)


def make_writer(fake: FakeApps) -> K8sWriter:
    w = K8sWriter.__new__(K8sWriter)
    w.apps = fake  # type: ignore[assignment]
    w.namespace = "boutique"
    return w


def test_set_env_removes_and_sets_with_json_patch() -> None:
    fake = FakeApps(
        [client.V1EnvVar(name="PORT", value="3550"), client.V1EnvVar(name="EXTRA_LATENCY", value="800ms")]
    )
    w = make_writer(fake)
    rev = w.set_env("productcatalogservice", {"EXTRA_LATENCY": None, "NEW_FLAG": "1"})
    assert rev == 7
    patch = fake.patches[0]
    assert isinstance(patch, list) and patch[0]["op"] == "replace"
    assert patch[0]["path"] == "/spec/template/spec/containers/0/env"
    names = [e["name"] for e in patch[0]["value"]]
    assert names == ["PORT", "NEW_FLAG"]  # EXTRA_LATENCY gone, NEW_FLAG appended


def test_rollout_restart_patches_template_annotation_and_waits() -> None:
    fake = FakeApps([])
    w = make_writer(fake)
    rev = w.rollout_restart("cartservice")
    assert rev == 7
    patch = fake.patches[0]
    assert isinstance(patch, dict)
    assert "kubectl.kubernetes.io/restartedAt" in patch["spec"]["template"]["metadata"]["annotations"]


def test_revisions_snapshot_lists_every_deployment() -> None:
    def dep(name: str, rev: str | None) -> Any:
        ann = {"deployment.kubernetes.io/revision": rev} if rev else {}
        return SimpleNamespace(metadata=SimpleNamespace(name=name, annotations=ann))

    fake = FakeApps([])
    fake.list_namespaced_deployment = lambda namespace, **_: SimpleNamespace(  # type: ignore[attr-defined]
        items=[dep("frontend", "5"), dep("cartservice", "2"), dep("fresh", None)]
    )
    assert make_writer(fake).revisions() == {"cartservice": 2, "frontend": 5}


def test_wait_settled_waits_for_terminating_pods(monkeypatch: Any) -> None:
    from rcagent_runner import k8s_rw  # noqa: PLC0415

    monkeypatch.setattr(k8s_rw.time, "sleep", lambda s: None)
    fake = FakeApps([])
    w = make_writer(fake)
    polls = iter([True, True, False])

    def pods(namespace: str, label_selector: str, **_: Any) -> Any:
        assert label_selector == "app=cartservice"
        terminating = next(polls)
        meta = SimpleNamespace(deletion_timestamp="now" if terminating else None)
        return SimpleNamespace(items=[SimpleNamespace(metadata=meta)])

    w.core = SimpleNamespace(list_namespaced_pod=pods)  # type: ignore[assignment]
    assert w.wait_settled("cartservice") == 7
    assert next(polls, "done") == "done"  # polled until no pod was terminating
