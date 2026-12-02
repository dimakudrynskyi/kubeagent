from pathlib import Path

from rcagent_core.settings import Settings


def test_prometheus_auth_from_env(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("PROMETHEUS_URL", "http://prom.example")
    monkeypatch.setenv("INGRESS_USER", "u")
    monkeypatch.setenv("INGRESS_PASSWORD", "p")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.prometheus_url == "http://prom.example"
    assert s.prometheus_auth == ("u", "p")


def test_prometheus_auth_absent_without_credentials() -> None:
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert s.prometheus_auth is None
    assert s.results_dir == Path("../results")
