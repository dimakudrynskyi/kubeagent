from pathlib import Path

import pytest

from rcagent_core.schemas import Scenario
from rcagent_runner.faults.network import build_network_body
from rcagent_runner.faults.stress import build_stress_body, chaos_name
from rcagent_runner.scenarios import by_id, expand_matrix, load_scenarios

CONFIG = Path(__file__).resolve().parents[3] / "configs" / "scenarios.yaml"


def test_scenarios_catalogue() -> None:
    scenarios = load_scenarios(CONFIG)
    ids = [s.id for s in scenarios]
    assert len(scenarios) == 12
    assert "cpu_stress-cartservice" in ids and "bad_deploy-frontend" in ids
    assert by_id(scenarios, "net_delay-checkoutservice").params["delay"]["latency"] == "500ms"
    assert by_id(scenarios, "bad_deploy-productcatalogservice").params["env"] == {"EXTRA_LATENCY": "800ms"}
    with pytest.raises(KeyError):
        by_id(scenarios, "nope")


def test_matrix_expansion_is_seeded_and_complete() -> None:
    scenarios = load_scenarios(CONFIG)
    plan_a = expand_matrix(scenarios, runs=3, configuration="a", seed=42)
    plan_b = expand_matrix(scenarios, runs=3, configuration="a", seed=42)
    assert plan_a == plan_b
    assert len(plan_a) == 36
    assert {(s.id, seq) for s, _, seq in plan_a} == {(s.id, seq) for s in scenarios for seq in (1, 2, 3)}
    assert plan_a != expand_matrix(scenarios, runs=3, configuration="a", seed=7)


def test_chaos_name_is_dns_safe() -> None:
    name = chaos_name("cpu_stress-cartservice", "20261020T120000Z-cpu_stress-cartservice-a-01")
    assert name == name.lower() and "_" not in name and len(name) <= 63


def test_stress_bodies() -> None:
    cpu = Scenario(
        id="cpu_stress-cartservice",
        fault_type="cpu_stress",
        target="cartservice",
        params={"mode": "one", "stressors": {"cpu": {"workers": 1, "load": 100}}},
    )
    body = build_stress_body(cpu, "rc-x", "boutique", "run1")
    assert body["kind"] == "StressChaos"
    assert body["spec"]["selector"] == {"namespaces": ["boutique"], "labelSelectors": {"app": "cartservice"}}
    assert body["spec"]["stressors"] == {"cpu": {"workers": 1, "load": 100}}
    assert body["metadata"]["labels"]["rcagent.kpi/run-id"] == "run1"

    mem = Scenario(
        id="mem_stress-cartservice",
        fault_type="mem_stress",
        target="cartservice",
        params={
            "stressors": {"memory": {"workers": 1, "size_fraction_of_limit": 0.95, "oomScoreAdj": -1000}}
        },
    )
    with pytest.raises(ValueError, match="memory_size"):
        build_stress_body(mem, "rc-y", "boutique", "run1")
    assert build_stress_body(mem, "rc-y", "boutique", "run1", memory_size="121MB")["spec"]["stressors"] == {
        "memory": {"workers": 1, "size": "121MB", "oomScoreAdj": -1000}
    }


def test_network_body() -> None:
    sc = Scenario(
        id="net_delay-frontend",
        fault_type="net_delay",
        target="frontend",
        params={"action": "delay", "direction": "to", "delay": {"latency": "500ms", "jitter": "100ms"}},
    )
    body = build_network_body(sc, "rc-z", "boutique", "run1")
    assert body["kind"] == "NetworkChaos"
    assert body["spec"]["action"] == "delay" and body["spec"]["direction"] == "to"
    assert body["spec"]["delay"] == {"latency": "500ms", "jitter": "100ms", "correlation": "25"}


def test_reinjection_after_freeze_selects_exactly_the_named_pods() -> None:
    from rcagent_runner.faults.stress import pod_selector  # noqa: PLC0415

    assert pod_selector("cartservice", "boutique") == {
        "namespaces": ["boutique"],
        "labelSelectors": {"app": "cartservice"},
    }
    assert pod_selector("cartservice", "boutique", ["cart-b", "cart-a"]) == {
        "pods": {"boutique": ["cart-a", "cart-b"]}
    }
    cpu = Scenario(id="cpu_stress-cartservice", fault_type="cpu_stress", target="cartservice", params={})
    body = build_stress_body(cpu, "rc-x", "boutique", "run1", pods=["cart-a"])
    assert body["spec"]["selector"] == {"pods": {"boutique": ["cart-a"]}}
    net = Scenario(id="net_delay-cartservice", fault_type="net_delay", target="cartservice", params={})
    assert build_network_body(net, "rc-z", "boutique", "run1", ["cart-a"])["spec"]["selector"] == {
        "pods": {"boutique": ["cart-a"]}
    }


class EnvWriter:
    def __init__(self, env: dict[str, str]) -> None:
        self.current = dict(env)
        self.patches: list[dict[str, str | None]] = []

    def env(self, deployment: str) -> dict[str, str | None]:
        return dict(self.current)

    def revision(self, deployment: str) -> int:
        return 3

    def set_env(self, deployment: str, values: dict[str, str | None]) -> int:
        self.patches.append(dict(values))
        for k, v in values.items():
            if v is None:
                self.current.pop(k, None)
            else:
                self.current[k] = v
        return 3 + len(self.patches)


def test_bad_deploy_cleanup_is_idempotent_after_an_agent_rollback() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from rcagent_runner.faults.deploy import BadDeployFault  # noqa: PLC0415

    sc = Scenario(
        id="bad_deploy-frontend",
        fault_type="bad_deploy",
        target="frontend",
        params={"env": {"PRODUCT_CATALOG_SERVICE_ADDR": "nowhere:3550", "EXTRA": "1"}},
    )
    writer = EnvWriter({"PORT": "8080", "PRODUCT_CATALOG_SERVICE_ADDR": "productcatalogservice:3550"})
    fault = BadDeployFault(sc, SimpleNamespace(writer=writer))  # type: ignore[arg-type]
    fault.inject("run1")
    assert writer.current["PRODUCT_CATALOG_SERVICE_ADDR"] == "nowhere:3550" and writer.current["EXTRA"] == "1"
    # the agent's rollback_deployment restores the previous template (EXTRA did not exist before)
    writer.current = {"PORT": "8080", "PRODUCT_CATALOG_SERVICE_ADDR": "productcatalogservice:3550"}
    fault.cleanup()
    assert fault.cleanup_noop and len(writer.patches) == 1  # nothing written: no new revision
    fault.cleanup()  # repeated cleanup: still nothing
    assert len(writer.patches) == 1
    # without a rollback the cleanup restores the env (removing the added variable)
    writer.current["EXTRA"] = "1"
    fault.cleanup()
    assert writer.patches[-1] == {"PRODUCT_CATALOG_SERVICE_ADDR": "productcatalogservice:3550", "EXTRA": None}
    assert "EXTRA" not in writer.current
