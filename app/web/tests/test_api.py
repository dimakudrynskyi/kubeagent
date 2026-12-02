"""Control-plane API: import of run records, incident listing, experiments aggregate, configs."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from apps.configs.models import ConfigVersion
from apps.incidents.importer import import_dir
from rcagent_core.schemas import (
    Detection,
    GroundTruth,
    IncidentRecord,
    Load,
    Outcome,
    RankedService,
    Ranking,
    Scenario,
    Versions,
)
from rcagent_core.store import RunStore

T0 = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)


def make_record(seq: int, ranks: list[str]) -> IncidentRecord:
    sc = Scenario(id="cpu_stress-cartservice", fault_type="cpu_stress", target="cartservice")
    return IncidentRecord(
        run_id=f"20261020T12000{seq}Z-cpu_stress-cartservice-a-0{seq}",
        experiment_id="unit",
        configuration="a",
        seed=1,
        seq=seq,
        scenario=sc,
        versions=Versions(rcagent_core="0.1.0", baro="0.2.2"),
        load=Load(users=20, rate=2),
        ground_truth=GroundTruth(fault_type="cpu_stress", target="cartservice", t_inject=T0),
        detection=Detection(t_detect=T0, trigger="bocpd_and_slo", latency_s=40.0 + seq),
        ranking=Ranking(
            version="0.2.2",
            window_from=T0,
            window_to=T0,
            anomaly_index=5,
            ranks=[RankedService(service=s, score=1.0) for s in ranks],
        ),
        outcome=Outcome(status="completed"),
    )


@pytest.mark.django_db
def test_import_is_idempotent_and_api_lists(tmp_path: Path, client_logged_in: APIClient) -> None:
    store = RunStore(tmp_path)
    store.write(make_record(1, ["cartservice", "frontend"]))
    store.write(make_record(2, ["frontend", "cartservice"]))
    (tmp_path / "raw" / ".active").mkdir()
    (tmp_path / "raw" / ".active" / "x.json").write_text("{}")

    assert import_dir(tmp_path / "raw") == {"created": 2, "updated": 0, "skipped": 1}
    assert import_dir(tmp_path / "raw") == {"created": 0, "updated": 2, "skipped": 1}

    r = client_logged_in.get("/api/incidents/", {"experiment_id": "unit"})
    assert r.status_code == 200 and r.json()["count"] == 2
    row = next(x for x in r.json()["results"] if x["seq"] == 2)
    assert row["rank_of_truth"] == 2 and row["top3"] == ["frontend", "cartservice"] and "record" not in row

    r = client_logged_in.get(f"/api/incidents/{row['run_id']}/")
    assert r.status_code == 200 and r.json()["record"]["ranking"]["ranks"][0]["service"] == "frontend"

    r = client_logged_in.get("/api/experiments")
    assert r.status_code == 200
    exp = r.json()[0]
    assert exp["experiment_id"] == "unit" and exp["n"] == 2
    assert exp["metrics"]["overall"]["ac1"] == 0.5 and exp["metrics"]["overall"]["ac3"] == 1.0


@pytest.mark.django_db
def test_incidents_filter_by_scenario_id(tmp_path: Path, client_logged_in: APIClient) -> None:
    store = RunStore(tmp_path)
    store.write(make_record(1, ["cartservice", "frontend"]))
    other = make_record(2, ["frontend", "cartservice"])
    other.scenario = Scenario(id="mem_stress-cartservice", fault_type="mem_stress", target="cartservice")
    store.write(other)
    import_dir(tmp_path / "raw")

    r = client_logged_in.get("/api/incidents/", {"scenario_id": "mem_stress-cartservice"})
    assert r.status_code == 200 and r.json()["count"] == 1
    assert r.json()["results"][0]["scenario_id"] == "mem_stress-cartservice"
    assert client_logged_in.get("/api/incidents/").json()["count"] == 2


@pytest.mark.django_db
def test_api_requires_auth() -> None:
    assert APIClient().get("/api/incidents/").status_code in (401, 403)


@pytest.fixture
def staff_client(db) -> APIClient:  # type: ignore[no-untyped-def]
    user = User.objects.create_user("admin", password="correct-horse-battery", is_staff=True)
    c = APIClient()
    c.force_authenticate(user)
    return c


@pytest.mark.django_db
def test_config_versions_publish_and_activate(client_logged_in: APIClient, staff_client: APIClient) -> None:
    # reading is open to any logged-in user; publishing and activating are staff-only
    assert (
        client_logged_in.post("/api/configs/detector", {"data": {"x": 1}}, format="json").status_code == 403
    )
    r = staff_client.post(
        "/api/configs/detector", {"data": {"window_minutes": 15}, "comment": "seed"}, format="json"
    )
    assert r.status_code == 201 and r.json()["version"] == 1 and r.json()["is_active"]
    r = staff_client.post("/api/configs/detector", {"data": {"window_minutes": 10}}, format="json")
    assert r.json()["version"] == 2
    assert ConfigVersion.active("detector").version == 2  # type: ignore[union-attr]
    assert client_logged_in.post("/api/configs/detector/1/activate").status_code == 403
    r = staff_client.post("/api/configs/detector/1/activate")
    assert r.status_code == 200 and ConfigVersion.active("detector").version == 1  # type: ignore[union-attr]
    assert staff_client.post("/api/configs/nope/1/activate").status_code == 404
    snap = client_logged_in.get("/api/configs/snapshot").json()
    assert snap == {"detector": {"version": 1, "config_version": 1, "window_minutes": 15}}
    assert client_logged_in.get("/api/configs/detector").status_code == 200
    assert client_logged_in.get("/api/configs/unknown").status_code == 404
