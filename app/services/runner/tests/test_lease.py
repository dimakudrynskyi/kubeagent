"""Cluster run lease (ConfigMap rcagent-run-lease) with a fake ConfigMap API; chaos cleanup keep-labels."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from kubernetes.client.rest import ApiException

from rcagent_runner.chaos import RUN_LABEL, ChaosClient, run_label
from rcagent_runner.lease import LEASE_NAME, LeaseError, LeaseHeldError, RunLease
from rcagent_runner.testing import T0, Clock


class FakeConfigMaps:
    """One ConfigMap with optimistic concurrency: replace needs the current resourceVersion."""

    def __init__(self, exists: bool = True) -> None:
        self.data: dict[str, str] = {}
        self.rv = 1
        self.exists = exists
        self.timeouts: list[Any] = []

    def read_namespaced_config_map(self, name: str, namespace: str, **kw: Any) -> Any:
        assert name == LEASE_NAME
        self.timeouts.append(kw.get("_request_timeout"))
        if not self.exists:
            raise ApiException(status=404, reason="Not Found")
        return SimpleNamespace(data=dict(self.data), metadata=SimpleNamespace(resource_version=str(self.rv)))

    def replace_namespaced_config_map(self, name: str, namespace: str, body: Any, **kw: Any) -> Any:
        self.timeouts.append(kw.get("_request_timeout"))
        if body.metadata.resource_version != str(self.rv):
            raise ApiException(status=409, reason="Conflict")
        self.data = dict(body.data)
        self.rv += 1
        return body


def lease(cms: FakeConfigMaps, holder: str, clock: Clock) -> RunLease:
    return RunLease(cms, "boutique", holder=holder, renew_s=3600, clock=clock.now)


def test_acquire_refuses_a_live_foreign_holder_and_takes_over_an_expired_one() -> None:
    cms, clock = FakeConfigMaps(), Clock()
    server = lease(cms, "server:1", clock)
    laptop = lease(cms, "laptop:2", clock)
    server.acquire("run-A")
    assert cms.data["holder_id"] == "server:1:run-A"
    with pytest.raises(LeaseHeldError, match="server:1:run-A"):
        laptop.acquire("run-B")
    held = laptop.foreign()
    assert held is not None and held.run_id == "run-A"
    assert laptop.protected_run_labels() == {run_label("run-A")}
    assert server.foreign() is None  # its own lease is not foreign
    clock.sleep(121)  # not renewed for longer than the ttl → expired
    assert laptop.foreign() is None
    laptop.acquire("run-B")
    assert cms.data["holder"] == "laptop:2"
    server.renew()  # the old holder notices it lost the lease and stops renewing
    assert server.held is False and cms.data["holder"] == "laptop:2"
    laptop.release()
    server.release()
    assert cms.data["holder"] == "" and all(t == 30 for t in cms.timeouts)


def test_renew_keeps_the_lease_valid_and_release_frees_it() -> None:
    cms, clock = FakeConfigMaps(), Clock()
    a = lease(cms, "a:1", clock)
    a.acquire("r1")
    clock.sleep(100)
    a.renew()
    clock.sleep(100)  # 200 s after acquire, 100 s after renewal: still valid
    with pytest.raises(LeaseHeldError):
        lease(cms, "b:2", clock).acquire("r2")
    a.acquire("r3")  # same holder: updates the run id
    assert cms.data["run_id"] == "r3"
    a.release()
    lease(cms, "b:2", clock).acquire("r2")


def test_concurrent_writer_loses_with_a_conflict() -> None:
    cms, clock = FakeConfigMaps(), Clock()
    a = lease(cms, "a:1", clock)
    st = a.read()
    lease(cms, "b:2", clock).acquire("rb")  # b wins between a's read and write
    with pytest.raises(LeaseHeldError, match="concurrently"):
        a._write(st, "a:1", "ra")


def test_missing_configmap_is_a_clear_error() -> None:
    with pytest.raises(LeaseError, match=r"run-lease-configmap\.yaml"):
        lease(FakeConfigMaps(exists=False), "a:1", Clock()).acquire("r")


def test_lease_time_is_aware_utc() -> None:
    cms, clock = FakeConfigMaps(), Clock()
    cms.data = {}  # the manifest ships no data: a free lease
    assert lease(cms, "b:2", clock).foreign() is None
    lease(cms, "a:1", clock).acquire("r")
    st = lease(cms, "b:2", clock).read()
    assert st.renewed_at == T0 and st.valid(T0 + timedelta(seconds=119))
    assert not st.valid(T0 + timedelta(seconds=120))


def test_cleanup_all_keeps_the_objects_of_a_live_lease_holder() -> None:
    items = {
        "stresschaos": [
            {"metadata": {"name": "mine", "labels": {RUN_LABEL: run_label("run-old")}}},
            {"metadata": {"name": "theirs", "labels": {RUN_LABEL: run_label("run-remote")}}},
            {"metadata": {"name": "unlabelled"}},
        ],
    }
    deleted: list[str] = []

    class Api:
        def list_namespaced_custom_object(self, **kw: Any) -> dict[str, Any]:
            return {"items": items.get(kw["plural"], [])}

        def delete_namespaced_custom_object(self, name: str, **kw: Any) -> None:
            deleted.append(name)

        def get_namespaced_custom_object(self, name: str, **kw: Any) -> None:
            raise ApiException(status=404)

    chaos = ChaosClient.__new__(ChaosClient)
    chaos.api = Api()  # type: ignore[assignment]
    chaos.namespace = "boutique"
    assert chaos.cleanup_all(keep_run_labels={run_label("run-remote")}) == 2
    assert deleted == ["mine", "unlabelled"]
    deleted.clear()
    assert chaos.cleanup_all() == 3


def test_forbidden_lease_names_the_manifest() -> None:
    class Forbidden(FakeConfigMaps):
        def read_namespaced_config_map(self, name: str, namespace: str, **kw: Any) -> Any:
            raise ApiException(status=403, reason="Forbidden")

    with pytest.raises(LeaseError, match=r"apply infra/manifests/rbac/rbac\.yaml"):
        lease(Forbidden(), "a:1", Clock()).acquire("r")
