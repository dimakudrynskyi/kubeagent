"""`K8sWriter` against mocked CoreV1Api / AppsV1Api (real kubernetes models, no API server)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest
from kubernetes import client
from kubernetes.client.rest import ApiException

from rcagent_actuator import k8s
from rcagent_actuator.k8s import (
    K8S_REQUEST_TIMEOUT_S,
    K8sWriter,
    RolloutError,
    template_digest,
    with_retries,
)

NS = "boutique"
TIMEOUT = K8S_REQUEST_TIMEOUT_S
UID = "uid-checkout"


def _template(env_value: str | None, pod_hash: str | None = None) -> client.V1PodTemplateSpec:
    labels = {"app": "checkoutservice"}
    if pod_hash:
        labels["pod-template-hash"] = pod_hash
    env = [client.V1EnvVar(name="EXTRA_LATENCY", value=env_value)] if env_value else None
    return client.V1PodTemplateSpec(
        metadata=client.V1ObjectMeta(labels=labels),
        spec=client.V1PodSpec(containers=[client.V1Container(name="server", image="checkout:v1", env=env)]),
    )


def _deployment(
    *,
    generation: int = 2,
    observed: int = 2,
    replicas: int = 1,
    ready: int = 1,
    revision: str = "2",
    env_value: str | None = "500ms",
) -> client.V1Deployment:
    return client.V1Deployment(
        metadata=client.V1ObjectMeta(
            name="checkoutservice",
            uid=UID,
            generation=generation,
            annotations={"deployment.kubernetes.io/revision": revision},
        ),
        spec=client.V1DeploymentSpec(
            replicas=replicas,
            selector=client.V1LabelSelector(match_labels={"app": "checkoutservice"}),
            template=_template(env_value),
        ),
        status=client.V1DeploymentStatus(
            observed_generation=observed,
            replicas=replicas,
            updated_replicas=ready,
            ready_replicas=ready,
            available_replicas=ready,
        ),
    )


def _rs(name: str, revision: int, env_value: str | None, pod_hash: str) -> client.V1ReplicaSet:
    return client.V1ReplicaSet(
        metadata=client.V1ObjectMeta(
            name=name,
            labels={"app": "checkoutservice", "pod-template-hash": pod_hash},
            annotations={"deployment.kubernetes.io/revision": str(revision)},
            owner_references=[
                client.V1OwnerReference(
                    api_version="apps/v1", kind="Deployment", name="checkoutservice", uid=UID
                )
            ],
        ),
        spec=client.V1ReplicaSetSpec(
            selector=client.V1LabelSelector(match_labels={"app": "checkoutservice"}),
            template=_template(env_value, pod_hash),
        ),
    )


def _pod(
    name: str, deleting: bool = False, phase: str = "Running", ready: bool | None = None
) -> client.V1Pod:
    conditions = None if ready is None else [client.V1PodCondition(type="Ready", status=str(ready))]
    return client.V1Pod(
        metadata=client.V1ObjectMeta(
            name=name, deletion_timestamp=datetime(2026, 10, 6, tzinfo=UTC) if deleting else None
        ),
        status=client.V1PodStatus(phase=phase, conditions=conditions),
    )


def _pods(*pods: client.V1Pod) -> client.V1PodList:
    return client.V1PodList(items=list(pods))


@pytest.fixture
def apis() -> tuple[MagicMock, MagicMock]:
    core, apps = MagicMock(), MagicMock()
    apps.list_namespaced_replica_set.return_value = client.V1ReplicaSetList(
        items=[_rs("checkoutservice-aaa", 1, None, "aaa"), _rs("checkoutservice-bbb", 2, "500ms", "bbb")]
    )
    return core, apps


@pytest.fixture
def writer(apis: tuple[MagicMock, MagicMock]) -> K8sWriter:
    core, apps = apis
    return K8sWriter.from_apis(core, apps, client.ApiClient(), NS)


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []
    monkeypatch.setattr(k8s.time, "sleep", slept.append)
    return slept


def test_patch_template_from_replicaset_is_a_json_patch_without_pod_template_hash(
    writer: K8sWriter, apis: tuple[MagicMock, MagicMock]
) -> None:
    _, apps = apis
    apps.read_namespaced_replica_set.return_value = _rs("checkoutservice-aaa", 1, None, "aaa")

    writer.patch_template_from_replicaset("checkoutservice", "checkoutservice-aaa")

    apps.read_namespaced_replica_set.assert_called_once_with(
        "checkoutservice-aaa", NS, _request_timeout=TIMEOUT
    )
    (name, ns, body), _ = apps.patch_namespaced_deployment.call_args
    assert (name, ns) == ("checkoutservice", NS)
    assert isinstance(body, list)  # list body = application/json-patch+json: replaces, never merges
    [op] = body
    assert op["op"] == "replace" and op["path"] == "/spec/template"
    assert op["value"]["metadata"]["labels"] == {"app": "checkoutservice"}
    assert "env" not in op["value"]["spec"]["containers"][0]  # the faulty env var is removed
    # the patched template digests like the RS's own template
    rs_template = client.ApiClient().sanitize_for_serialization(_template(None, "aaa"))
    assert template_digest(op["value"]) == template_digest(rs_template)


def test_deployment_state_classifies_pods_and_digests_templates(
    writer: K8sWriter, apis: tuple[MagicMock, MagicMock]
) -> None:
    core, apps = apis
    apps.read_namespaced_deployment.return_value = _deployment()
    core.list_namespaced_pod.return_value = _pods(
        _pod("p-live"),
        _pod("p-deleting", deleting=True),
        _pod("p-evicted", phase="Failed"),
        _pod("p-done", phase="Succeeded"),
    )

    s = writer.deployment_state("checkoutservice")

    core.list_namespaced_pod.assert_called_once_with(
        NS, label_selector="app=checkoutservice", _request_timeout=TIMEOUT
    )
    assert s["pods"] == ["p-live"]
    assert s["terminating"] == ["p-deleting"]
    assert s["finished"] == ["p-done", "p-evicted"]
    assert s["revision"] == 2 and s["template_hash"] == "bbb"
    assert s["env"] == {"server": {"EXTRA_LATENCY": "500ms"}}
    assert [r["name"] for r in s["replicasets"]] == ["checkoutservice-aaa", "checkoutservice-bbb"]
    # Deployment template == template of the RS of revision 2, pod-template-hash ignored
    assert s["template_digest"] == s["replicasets"][1]["template_digest"]
    assert s["template_digest"] != s["replicasets"][0]["template_digest"]
    assert s["rollout_complete"] is True


def test_deployment_state_ignores_replicasets_of_other_owners(
    writer: K8sWriter, apis: tuple[MagicMock, MagicMock]
) -> None:
    core, apps = apis
    foreign = _rs("other-ccc", 9, None, "ccc")
    foreign.metadata.owner_references[0].uid = "someone-else"
    apps.list_namespaced_replica_set.return_value = client.V1ReplicaSetList(items=[foreign])
    apps.read_namespaced_deployment.return_value = _deployment()
    core.list_namespaced_pod.return_value = _pods()
    assert writer.deployment_state("checkoutservice")["replicasets"] == []


def test_wait_ready_waits_out_generation_terminating_and_gone_pods(
    writer: K8sWriter, apis: tuple[MagicMock, MagicMock], _no_sleep: list[float]
) -> None:
    core, apps = apis
    apps.read_namespaced_deployment.side_effect = [
        _deployment(generation=3, observed=2),  # controller has not seen the patch yet
        _deployment(generation=3, observed=3),
        _deployment(generation=3, observed=3),
        _deployment(generation=3, observed=3),
        _deployment(generation=3, observed=3),
    ]
    core.list_namespaced_pod.side_effect = [
        _pods(_pod("old")),
        _pods(_pod("old", deleting=True), _pod("new")),  # old pod still terminating
        _pods(_pod("old")),  # the deleted pod is listed again (stale cache) -> `gone` not satisfied
        _pods(_pod("new"), _pod("extra")),  # surge pod: 2 live for 1 replica
        _pods(_pod("new"), _pod("evicted", phase="Failed")),  # finished pods do not block
    ]

    writer.wait_ready("checkoutservice", timeout_s=60, gone=["old"])

    assert apps.read_namespaced_deployment.call_count == 5
    assert len(_no_sleep) == 4


def test_wait_pods_ready_waits_only_for_new_pods(
    writer: K8sWriter, apis: tuple[MagicMock, MagicMock], _no_sleep: list[float]
) -> None:
    core, apps = apis
    apps.read_namespaced_deployment.return_value = _deployment(replicas=2, ready=0)  # never rollout-complete
    core.list_namespaced_pod.side_effect = [
        _pods(_pod("old", ready=False)),  # the scale is not observed yet
        _pods(_pod("old", ready=False), _pod("new", ready=False)),  # new pod starting
        _pods(_pod("old", ready=True), _pod("new", ready=False)),  # old pod flaps Ready: excluded
        _pods(_pod("old", ready=False), _pod("new", ready=True)),
    ]

    assert writer.wait_pods_ready("checkoutservice", 1, timeout_s=60, exclude=["old"]) == ["new"]
    assert len(_no_sleep) == 3


def test_deployment_state_lists_ready_pods(writer: K8sWriter, apis: tuple[MagicMock, MagicMock]) -> None:
    core, apps = apis
    apps.read_namespaced_deployment.return_value = _deployment()
    core.list_namespaced_pod.return_value = _pods(_pod("a", ready=True), _pod("b", ready=False), _pod("c"))
    s = writer.deployment_state("checkoutservice")
    assert s["pods"] == ["a", "b", "c"] and s["ready_pods"] == ["a"]


def test_wait_pods_ready_times_out(
    writer: K8sWriter, apis: tuple[MagicMock, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, apps = apis
    apps.read_namespaced_deployment.return_value = _deployment(ready=0)
    core.list_namespaced_pod.return_value = _pods(_pod("old", ready=False))
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(k8s.time, "monotonic", lambda: next(clock))
    with pytest.raises(RolloutError, match="1 new pod\\(s\\) not Ready within 30s"):
        writer.wait_pods_ready("checkoutservice", 1, timeout_s=30, exclude=["old"])


def test_wait_ready_times_out(
    writer: K8sWriter, apis: tuple[MagicMock, MagicMock], monkeypatch: pytest.MonkeyPatch
) -> None:
    core, apps = apis
    apps.read_namespaced_deployment.return_value = _deployment(ready=0)
    core.list_namespaced_pod.return_value = _pods()
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(k8s.time, "monotonic", lambda: next(clock))
    with pytest.raises(RolloutError, match="not Ready within 30s"):
        writer.wait_ready("checkoutservice", timeout_s=30)


def test_with_retries_retries_transient_but_not_forbidden(_no_sleep: list[float]) -> None:
    calls: list[int] = []

    def flaky() -> str:
        calls.append(1)
        if len(calls) < 3:
            raise ApiException(status=503, reason="Service Unavailable")
        return "ok"

    assert with_retries(flaky, "flaky") == "ok"
    assert len(calls) == 3
    assert _no_sleep == [0.5, 1.0]  # exponential backoff

    forbidden = MagicMock(side_effect=ApiException(status=403, reason="Forbidden"))
    with pytest.raises(ApiException) as exc:
        with_retries(forbidden, "forbidden")
    assert exc.value.status == 403
    assert forbidden.call_count == 1  # RBAC denial is not transient

    always: Any = MagicMock(side_effect=ApiException(status=503))
    with pytest.raises(ApiException):
        with_retries(always, "always", retries=5)
    assert always.call_count == 5


def test_delete_pod_tolerates_already_gone(writer: K8sWriter, apis: tuple[MagicMock, MagicMock]) -> None:
    core, _ = apis
    core.delete_namespaced_pod.side_effect = ApiException(status=404)
    writer.delete_pod("p-gone")  # no exception: the goal is reached
    core.delete_namespaced_pod.side_effect = ApiException(status=403)
    with pytest.raises(ApiException):
        writer.delete_pod("p-forbidden")


def test_scale_restart_and_configmap_bodies(writer: K8sWriter, apis: tuple[MagicMock, MagicMock]) -> None:
    core, apps = apis
    writer.scale("frontend", 2)
    apps.patch_namespaced_deployment.assert_called_with(
        "frontend", NS, {"spec": {"replicas": 2}}, _request_timeout=TIMEOUT
    )
    writer.rollout_restart("frontend-proxy")
    (_, _, body), _ = apps.patch_namespaced_deployment.call_args
    assert "rcagent/restartedAt" in body["spec"]["template"]["metadata"]["annotations"]
    writer.patch_configmap("frontend-proxy-config", {"rate_limit_rps": "3"})
    core.patch_namespaced_config_map.assert_called_once_with(
        "frontend-proxy-config", NS, {"data": {"rate_limit_rps": "3"}}, _request_timeout=TIMEOUT
    )
    core.read_namespaced_config_map.return_value = client.V1ConfigMap(data={"rate_limit_rps": "100000"})
    assert writer.get_configmap_value("frontend-proxy-config", "rate_limit_rps") == "100000"
    assert writer.get_configmap_value("frontend-proxy-config", "missing") is None


API_METHODS = [
    ("apps", "read_namespaced_deployment"),
    ("core", "list_namespaced_pod"),
    ("apps", "list_namespaced_replica_set"),
    ("core", "read_namespaced_config_map"),
    ("core", "delete_namespaced_pod"),
    ("apps", "patch_namespaced_deployment"),
    ("apps", "read_namespaced_replica_set"),
    ("core", "patch_namespaced_config_map"),
]


def test_every_api_call_has_a_request_timeout(writer: K8sWriter, apis: tuple[MagicMock, MagicMock]) -> None:
    """A hung API server cannot stall an action: each request carries `_request_timeout`."""
    core, apps = apis
    apps.read_namespaced_deployment.return_value = _deployment()
    core.list_namespaced_pod.return_value = _pods(_pod("p-live", ready=True))
    apps.read_namespaced_replica_set.return_value = _rs("checkoutservice-aaa", 1, None, "aaa")
    core.read_namespaced_config_map.return_value = client.V1ConfigMap(data={"rate_limit_rps": "1"})

    writer.deployment_state("checkoutservice")
    writer.get_configmap_value("frontend-proxy-config", "rate_limit_rps")
    writer.delete_pod("p-live")
    writer.scale("checkoutservice", 2)
    writer.patch_template_from_replicaset("checkoutservice", "checkoutservice-aaa")
    writer.rollout_restart("checkoutservice")
    writer.patch_configmap("frontend-proxy-config", {"rate_limit_rps": "3"})

    assert K8S_REQUEST_TIMEOUT_S == 30
    for api_name, method in API_METHODS:
        mock = getattr(core if api_name == "core" else apps, method)
        assert mock.call_args_list, f"{method} not called"
        for call in mock.call_args_list:
            assert call.kwargs.get("_request_timeout") == TIMEOUT, method
