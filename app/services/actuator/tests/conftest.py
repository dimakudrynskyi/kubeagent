"""Fixtures of the actuator tests: an in-memory cluster model implementing `Writer`, an in-memory
store and the FastAPI test client. Nothing here talks to a real cluster."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Collection, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from rcagent_actuator.actions import build_actions
from rcagent_actuator.app import create_app
from rcagent_actuator.k8s import RESTART_ANNOTATION, TEMPLATE_HASH_LABEL, RolloutError, template_digest
from rcagent_actuator.state import ActionStore, utcnow
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import ActionRecord, ActionRequest

POLICY_PATH = Path(__file__).resolve().parents[3] / "configs" / "policy.yaml"
TOKEN = "test-token"  # noqa: S105
WRITE_METHODS = frozenset(
    {"delete_pod", "scale", "patch_template_from_replicaset", "rollout_restart", "patch_configmap"}
)


def _hash(template: dict[str, Any]) -> str:
    return hashlib.sha1(json.dumps(template, sort_keys=True).encode()).hexdigest()[:10]  # noqa: S324


class FakeCluster:
    """Deployments with ReplicaSets, revisions and pods, plus ConfigMaps; mimics the Deployment
    controller closely enough for the actions: a template change creates (or re-adopts) a ReplicaSet
    with the next revision and replaces the pods; a deleted pod is recreated immediately; a scale-down
    removes not-Ready pods first (as the ReplicaSet controller does).

    Pods in `not_ready` stay live but never Ready (e.g. CrashLoopBackOff): `wait_ready` (the whole
    Deployment) raises `RolloutError` while the Deployment has one; `wait_pods_ready` checks its
    condition at once (the fake has no time) and raises when it is not met."""

    def __init__(self) -> None:
        self.deployments: dict[str, dict[str, Any]] = {}
        self.replicasets: dict[str, dict[str, Any]] = {}
        self.pods: dict[str, dict[str, Any]] = {}
        self.configmaps: dict[str, dict[str, str]] = {}
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.fail_on: dict[str, Exception] = {}
        self.on_write: Callable[[str], None] | None = None
        # method -> callback(args), run when the method is called (e.g. block in wait_ready)
        self.hooks: dict[str, Callable[[tuple[Any, ...]], None]] = {}
        self.not_ready: set[str] = set()
        self._n = 0

    # ------------------------------------------------------------------ model

    def _next(self) -> int:
        self._n += 1
        return self._n

    def add_deployment(self, name: str, replicas: int = 1, image: str | None = None) -> None:
        template = {
            "metadata": {"labels": {"app": name}, "annotations": {}},
            "spec": {"containers": [{"name": "server", "image": image or f"{name}:v1", "env": {}}]},
        }
        self.deployments[name] = {"replicas": replicas, "template": template, "revision": 0}
        self._rollout(name)

    def deploy(self, name: str, image: str | None = None, env: dict[str, str] | None = None) -> None:
        """A new release (as the runner's bad_deploy fault does): new template, new revision."""
        t = copy.deepcopy(self.deployments[name]["template"])
        c = t["spec"]["containers"][0]
        if image is not None:
            c["image"] = image
        if env is not None:
            c["env"] = {**c["env"], **env}
        self.deployments[name]["template"] = t
        self._rollout(name)

    def _owned(self, deployment: str) -> list[str]:
        return [n for n, rs in self.replicasets.items() if rs["deployment"] == deployment]

    def _rollout(self, name: str) -> None:
        d = self.deployments[name]
        h = _hash(d["template"])
        rs_name = f"{name}-{h}"
        current = [n for n in self._owned(name) if self.replicasets[n]["revision"] == d["revision"]]
        if current != [rs_name]:
            revision = max([self.replicasets[n]["revision"] for n in self._owned(name)] or [0]) + 1
            if rs_name not in self.replicasets:
                t = copy.deepcopy(d["template"])
                t["metadata"]["labels"][TEMPLATE_HASH_LABEL] = h
                self.replicasets[rs_name] = {"deployment": name, "template": t, "hash": h, "revision": 0}
            self.replicasets[rs_name]["revision"] = revision
            d["revision"] = revision
        self._reconcile(name)

    def _current_rs(self, name: str) -> str:
        d = self.deployments[name]
        return next(n for n in self._owned(name) if self.replicasets[n]["revision"] == d["revision"])

    def _reconcile(self, name: str) -> None:
        rs = self._current_rs(name)
        for p in [p for p, v in self.pods.items() if v["deployment"] == name and v["rs"] != rs]:
            del self.pods[p]
        live = sorted((p for p, v in self.pods.items() if v["rs"] == rs), key=lambda p: p in self.not_ready)
        for p in live[self.deployments[name]["replicas"] :]:
            del self.pods[p]
        for _ in range(self.deployments[name]["replicas"] - len(live)):
            self.pods[f"{rs}-p{self._next()}"] = {"deployment": name, "rs": rs}

    def image(self, name: str) -> str:
        return str(self.deployments[name]["template"]["spec"]["containers"][0]["image"])

    # ------------------------------------------------------------------ Writer protocol

    def _record(self, method: str, *args: Any) -> None:
        self.calls.append((method, args))
        if method in self.fail_on:
            raise self.fail_on.pop(method)
        if method in WRITE_METHODS and self.on_write is not None:
            self.on_write(method)
        if method in self.hooks:
            self.hooks[method](args)

    @property
    def writes(self) -> list[tuple[str, tuple[Any, ...]]]:
        return [c for c in self.calls if c[0] in WRITE_METHODS]

    def deployment_state(self, name: str) -> dict[str, Any]:
        self._record("deployment_state", name)
        d = self.deployments[name]
        containers = d["template"]["spec"]["containers"]
        rs_list = sorted(
            (
                {
                    "name": n,
                    "revision": self.replicasets[n]["revision"],
                    "template_hash": self.replicasets[n]["hash"],
                    "template_digest": template_digest(self.replicasets[n]["template"]),
                }
                for n in self._owned(name)
            ),
            key=lambda r: (r["revision"], r["name"]),
        )
        pods = sorted(p for p, v in self.pods.items() if v["deployment"] == name)
        ready = [p for p in pods if p not in self.not_ready]
        return {
            "name": name,
            "replicas": d["replicas"],
            "ready_replicas": len(ready),
            "updated_replicas": len(pods),
            "available_replicas": len(pods),
            "revision": d["revision"],
            "template_hash": self.replicasets[self._current_rs(name)]["hash"],
            "template_digest": template_digest(d["template"]),
            "images": {c["name"]: c["image"] for c in containers},
            "env": {c["name"]: dict(c["env"]) for c in containers},
            "restarted_at": d["template"]["metadata"]["annotations"].get(RESTART_ANNOTATION),
            "pods": pods,
            "ready_pods": ready,
            "terminating": [],
            "finished": [],
            "replicasets": rs_list,
            "rollout_complete": len(ready) == d["replicas"],
        }

    def delete_pod(self, name: str) -> None:
        self._record("delete_pod", name)
        dep = self.pods.pop(name)["deployment"]
        self._reconcile(dep)

    def wait_ready(self, deployment: str, timeout_s: int = 300, gone: Collection[str] = ()) -> None:
        self._record("wait_ready", deployment, timeout_s, tuple(gone))
        if any(v["deployment"] == deployment and p in self.not_ready for p, v in self.pods.items()):
            raise RolloutError(f"deployment/{deployment} not Ready within {timeout_s}s")

    def wait_pods_ready(
        self, deployment: str, count: int, timeout_s: int = 300, exclude: Collection[str] = ()
    ) -> list[str]:
        self._record("wait_pods_ready", deployment, count, timeout_s, tuple(exclude))
        ready = sorted(
            p
            for p, v in self.pods.items()
            if v["deployment"] == deployment and p not in self.not_ready and p not in set(exclude)
        )
        if len(ready) < count:
            raise RolloutError(f"deployment/{deployment}: {count} new pod(s) not Ready within {timeout_s}s")
        return ready

    def scale(self, deployment: str, replicas: int) -> None:
        self._record("scale", deployment, replicas)
        self.deployments[deployment]["replicas"] = replicas
        self._reconcile(deployment)

    def patch_template_from_replicaset(self, deployment: str, rs_name: str) -> None:
        self._record("patch_template_from_replicaset", deployment, rs_name)
        t = copy.deepcopy(self.replicasets[rs_name]["template"])
        t["metadata"]["labels"].pop(TEMPLATE_HASH_LABEL, None)
        self.deployments[deployment]["template"] = t
        self._rollout(deployment)

    def rollout_restart(self, deployment: str) -> None:
        self._record("rollout_restart", deployment)
        t = copy.deepcopy(self.deployments[deployment]["template"])
        t["metadata"]["annotations"][RESTART_ANNOTATION] = f"restart-{self._next()}"
        self.deployments[deployment]["template"] = t
        self._rollout(deployment)

    def get_configmap_value(self, name: str, key: str) -> str | None:
        self._record("get_configmap_value", name, key)
        return self.configmaps.get(name, {}).get(key)

    def patch_configmap(self, name: str, data: dict[str, str]) -> None:
        self._record("patch_configmap", name, dict(data))
        self.configmaps.setdefault(name, {}).update(data)


# ---------------------------------------------------------------------------- fixtures


@pytest.fixture(autouse=True)
def _no_env_kill_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("KILL_SWITCH", raising=False)


@pytest.fixture
def cluster() -> FakeCluster:
    c = FakeCluster()
    c.add_deployment("frontend", replicas=1)
    c.add_deployment("cartservice", replicas=2)
    c.add_deployment("checkoutservice", replicas=1, image="checkoutservice:v1")
    c.deploy("checkoutservice", env={"EXTRA_LATENCY": "500ms"})  # revision 2: the faulty release
    c.add_deployment("frontend-proxy", replicas=1, image="envoyproxy/envoy:v1.39.1")
    c.configmaps["frontend-proxy-config"] = {"rate_limit_rps": "100000", "envoy.yaml": "..."}
    c.calls.clear()
    return c


@pytest.fixture
def policy() -> PolicyConfig:
    return PolicyConfig.load(POLICY_PATH)


@pytest.fixture
def store() -> ActionStore:
    return ActionStore("sqlite://")


@pytest.fixture
def actions(cluster: FakeCluster, policy: PolicyConfig) -> dict[str, Any]:
    return dict(build_actions(cluster, policy))


@pytest.fixture
def auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def make_client(
    store: ActionStore, cluster: FakeCluster, policy: PolicyConfig
) -> Iterator[Callable[..., TestClient]]:
    clients: list[TestClient] = []

    def make(**kwargs: Any) -> TestClient:
        kwargs.setdefault("token", TOKEN)
        app = create_app(kwargs.pop("store", store), cluster, policy, **kwargs)
        c = TestClient(app)
        c.__enter__()  # runs the lifespan (startup recovery)
        clients.append(c)
        return c

    yield make
    for c in clients:
        c.__exit__(None, None, None)


@pytest.fixture
def client(make_client: Callable[..., TestClient]) -> TestClient:
    return make_client()


@pytest.fixture
def interrupted(store: ActionStore, actions: dict[str, Any]) -> Callable[..., ActionRecord]:
    """Persist an action exactly as the service does up to `state` ("before_recorded" or
    "executing"), i.e. as if the process died right after that transition."""

    def make(request: ActionRequest, state: str = "executing") -> ActionRecord:
        rec = store.insert(request)
        action = actions[request.action]
        before = action.record_before(request.target, request.params)
        rec = store.transition(
            rec.action_id,
            "requested",
            "before_recorded",
            before=before,
            undo=action.undo_spec(before),
            t_before_recorded=utcnow(),
        )
        if state == "executing":
            rec = store.transition(rec.action_id, "before_recorded", "executing")
        return rec

    return make
