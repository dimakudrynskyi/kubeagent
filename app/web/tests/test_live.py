"""Live view of runs: `LiveRun` upserted from stage events, `GET /api/control/live`."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from apps.control.models import LiveRun
from apps.incidents.importer import import_dir
from apps.incidents.models import Incident
from rcagent_core.store import RunStore
from tests.conftest import BRAIN_TOKEN, RUNNER_TOKEN, FakeServices, bearer
from tests.test_control import RUN3, s, stage3_record


@pytest.mark.django_db
def test_stage_events_build_a_live_run(services: FakeServices) -> None:
    c = bearer(RUNNER_TOKEN)
    queued = {
        "experiment_id": "ui",
        "scenario_id": "cpu_stress-cartservice",
        "fault_type": "cpu_stress",
        "target": "cartservice",
        "configuration": "full",
        "llm": "claude-haiku",
        "mode": "auto",
    }
    for stage, detail in [
        ("queued", queued),
        ("baseline", {}),
        ("ranked", {"top3": ["cartservice", "frontend", "checkoutservice"]}),
    ]:
        resp = c.post(
            "/api/control/events", {"run_id": "r1", "stage": stage, "detail": detail}, format="json"
        )
        assert resp.status_code == 202
    run = LiveRun.objects.get(run_id="r1")
    assert run.status == "active" and run.stage == "ranked"
    assert [s["stage"] for s in run.stages] == ["queued", "baseline", "ranked"]
    assert run.fault_type == "cpu_stress" and run.llm == "claude-haiku" and run.mode == "auto"


@pytest.mark.django_db
def test_terminal_stages_and_out_of_order_events(services: FakeServices) -> None:
    c = bearer(RUNNER_TOKEN)
    c.post("/api/control/events", {"run_id": "r2", "stage": "queued", "detail": {}}, format="json")
    c.post(
        "/api/control/events",
        {"run_id": "r2", "stage": "record_written", "detail": {"path": "nowhere/x.json"}},
        format="json",
    )
    run = LiveRun.objects.get(run_id="r2")
    assert (
        run.status == "done" and run.incident is None
    )  # import failed -> still done (finished on the stand)
    # the brain's late event
    bearer(BRAIN_TOKEN).post(
        "/api/control/events", {"run_id": "r2", "stage": "done", "detail": {}}, format="json"
    )
    run.refresh_from_db()
    assert run.status == "done" and run.stage == "record_written"
    assert [s["stage"] for s in run.stages] == ["queued", "record_written", "done"]
    # a retry: identical (stage, detail) is dropped, a different detail is a new entry
    retry = {"run_id": "r2", "stage": "record_written", "detail": {"path": "nowhere/x.json"}}
    c.post("/api/control/events", retry, format="json")
    run.refresh_from_db()
    assert len(run.stages) == 3
    c.post("/api/control/events", {**retry, "detail": {}}, format="json")
    run.refresh_from_db()
    assert len(run.stages) == 4


@pytest.mark.django_db
def test_failed_stage(services: FakeServices) -> None:
    bearer(RUNNER_TOKEN).post(
        "/api/control/events", {"run_id": "r3", "stage": "failed", "detail": {"error": "x"}}, format="json"
    )
    assert LiveRun.objects.get(run_id="r3").status == "failed"


@pytest.mark.django_db
def test_live_view_stale_rule_and_window(
    services: FakeServices, staff: APIClient, plain_user: APIClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    services.reply("GET", "/status", 200, {"active_run": "r5", "active_stage": "detecting"})
    services.reply(
        "GET",
        "/kill-switch",
        200,
        {"enabled": False, "reason": "", "changed_at": None, "changed_by": None, "env_override": False},
    )
    services.reply("GET", "/budget", 200, {"spent_today_usd": 0.5})
    now = timezone.now()
    LiveRun.objects.create(
        run_id="old",
        source="runner",
        stage="detecting",
        stages=[],
        status="active",
        t_started=now - timedelta(hours=2),
        t_updated=now - timedelta(minutes=41),
    )
    LiveRun.objects.create(
        run_id="fresh",
        source="runner",
        stage="detecting",
        stages=[],
        status="active",
        t_started=now,
        t_updated=now,
    )
    LiveRun.objects.create(
        run_id="done-yesterday",
        source="runner",
        stage="record_written",
        stages=[],
        status="done",
        t_started=now - timedelta(days=2),
        t_updated=now - timedelta(days=2),
    )
    LiveRun.objects.create(
        run_id="done-today",
        source="runner",
        stage="record_written",
        stages=[],
        status="done",
        t_started=now - timedelta(hours=1),
        t_updated=now - timedelta(hours=1),
    )
    monkeypatch.setattr(
        "apps.control.views.build_snapshot",
        lambda: {
            "chaos": [
                {
                    "kind": "StressChaos",
                    "name": "c",
                    "namespace": "boutique",
                    "target": "cartservice",
                    "phase": "Running",
                    "started": None,
                    "duration": None,
                }
            ]
        },
    )
    body = staff.get("/api/control/live").json()
    by_id = {r["run_id"]: r for r in body["runs"]}
    assert set(by_id) == {"old", "fresh", "done-today"}
    assert by_id["old"]["status"] == "stale" and by_id["fresh"]["status"] == "active"
    assert body["runner"]["active_run"] == "r5"
    assert body["kill_switch"]["enabled"] is False and body["budget"]["spent_today_usd"] == 0.5
    assert body["chaos_active"][0]["target"] == "cartservice" and body["approvals_pending"] == 0
    plain = plain_user.get("/api/control/live").json()
    assert plain["runner"] is None and plain["kill_switch"] is None and plain["budget"] is None
    assert {r["run_id"] for r in plain["runs"]} == set(by_id)


@pytest.mark.django_db
def test_record_written_links_the_incident_of_its_own_experiment(
    services: FakeServices, settings: Any, tmp_path: Path
) -> None:
    settings.RESULTS_DIR = tmp_path / "results"
    store = RunStore(settings.RESULTS_DIR)
    # the same run id in another experiment, newer (Incident orders by -t_created): a lookup by
    # run_id alone would pick it
    store.write(stage3_record().model_copy(update={"experiment_id": "other", "t_created": s(3600)}))
    import_dir(settings.RESULTS_DIR / "raw")
    written = store.write(stage3_record())
    resp = bearer(RUNNER_TOKEN).post(
        "/api/control/events",
        {"run_id": RUN3, "stage": "record_written", "detail": {"path": str(written)}},
        format="json",
    )
    assert resp.status_code == 202 and resp.json() == {"ok": True, "imported": RUN3}
    assert Incident.objects.filter(run_id=RUN3).count() == 2
    run = LiveRun.objects.get(run_id=RUN3)
    assert run.status == "done"
    assert run.incident_id == Incident.objects.get(run_id=RUN3, experiment_id="unit3").pk


@pytest.mark.django_db
def test_failed_run_is_not_revived(services: FakeServices) -> None:
    c = bearer(RUNNER_TOKEN)
    c.post(
        "/api/control/events", {"run_id": "r6", "stage": "failed", "detail": {"error": "x"}}, format="json"
    )
    c.post("/api/control/events", {"run_id": "r6", "stage": "ranked", "detail": {}}, format="json")
    run = LiveRun.objects.get(run_id="r6")
    assert run.status == "failed" and run.stage == "failed"
    assert [e["stage"] for e in run.stages] == ["failed", "ranked"]


@pytest.mark.django_db
def test_live_view_survives_snapshot_and_service_failures(
    services: FakeServices, staff: APIClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> dict[str, Any]:
        raise RuntimeError("cluster down")

    monkeypatch.setattr("apps.control.views.build_snapshot", broken)
    services.reply("GET", "/status", 200, {"active_run": None})
    services.reply("GET", "/kill-switch", 200, {"enabled": False})
    services.reply("GET", "/budget", 500, {"detail": "boom"})
    resp = staff.get("/api/control/live")
    assert resp.status_code == 200
    body = resp.json()
    assert body["chaos_active"] == [] and "cluster down" in body["chaos_error"]
    assert "boom" in body["budget"]["error"]
    assert body["runner"] == {"active_run": None}


@pytest.mark.django_db
def test_live_upsert_failure_never_blocks_the_broadcast(
    services: FakeServices, monkeypatch: pytest.MonkeyPatch, events: Callable[[], dict[str, Any]]
) -> None:
    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("db down")

    monkeypatch.setattr("apps.control.views.record_stage", broken)
    resp = bearer(RUNNER_TOKEN).post(
        "/api/control/events", {"run_id": "r7", "stage": "queued", "detail": {}}, format="json"
    )
    assert resp.status_code == 202
    got = events()
    assert got["run_id"] == "r7" and got["stage"] == "queued"
    assert not LiveRun.objects.filter(run_id="r7").exists()
