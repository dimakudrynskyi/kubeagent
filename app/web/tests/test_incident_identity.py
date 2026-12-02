"""Incident identity (experiment_id, run_id), integer remediation counts, the (b) localization rule,
cleanup-undone audit rows and the experiments remediation aggregate."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from django.contrib.auth.models import User
from rest_framework.test import APIClient

from apps.control.models import ActionAudit
from apps.incidents.importer import import_dir
from apps.incidents.models import Incident
from rcagent_core.schemas import (
    AgentTrace,
    Cleanup,
    Decision,
    IncidentRecord,
    LLMRef,
    Outcome,
)
from rcagent_core.store import RunStore
from tests.test_control import RUN3, action, base_record, s, stage3_record


@pytest.fixture
def user(db: Any) -> APIClient:
    u = User.objects.create_user("viewer", password="correct-horse-battery")
    c = APIClient()
    c.force_authenticate(u)
    return c


def copy_to(record: IncidentRecord, experiment: str) -> IncidentRecord:
    return record.model_copy(update={"experiment_id": experiment})


@pytest.mark.django_db
def test_same_run_id_in_two_experiments_is_two_incidents(tmp_path: Path, user: APIClient) -> None:
    store = RunStore(tmp_path)
    original = stage3_record()
    store.write(original)
    store.write(copy_to(original, "unit3-rr"))
    assert import_dir(tmp_path / "raw") == {"created": 2, "updated": 0, "skipped": 0}
    assert import_dir(tmp_path / "raw") == {"created": 0, "updated": 2, "skipped": 0}
    assert Incident.objects.filter(run_id=RUN3).count() == 2
    # the audit rows of the shared actions stay linked to the first imported incident
    first = Incident.objects.get(run_id=RUN3, experiment_id="unit3")
    assert {a.incident_id for a in ActionAudit.objects.all()} == {first.pk}

    r = user.get(f"/api/incidents/{RUN3}/")
    assert r.status_code == 409 and r.json()["experiments"] == ["unit3", "unit3-rr"]
    r = user.get(f"/api/incidents/{RUN3}/", {"experiment": "unit3-rr"})
    assert r.status_code == 200 and r.json()["experiment_id"] == "unit3-rr"
    r = user.get(f"/api/incidents/{RUN3}/", {"experiment_id": "unit3"})
    assert r.status_code == 200 and r.json()["experiment_id"] == "unit3"
    assert user.get(f"/api/incidents/{RUN3}/", {"experiment": "nope"}).status_code == 404
    assert user.get("/api/incidents/unknown-run/").status_code == 404
    assert user.get("/api/incidents/", {"experiment": "unit3"}).json()["count"] == 1


@pytest.mark.django_db
def test_unambiguous_run_id_url_keeps_working(tmp_path: Path, user: APIClient) -> None:
    RunStore(tmp_path).write(stage3_record())
    import_dir(tmp_path / "raw")
    assert user.get(f"/api/incidents/{RUN3}/").status_code == 200


@pytest.mark.django_db
def test_import_stores_integer_counts_not_rounded_shares(tmp_path: Path) -> None:
    rec = stage3_record()
    # a dry-run action executed alongside: it counts as executed but not toward the live denominator
    rec = rec.model_copy(
        update={
            "actions": [*rec.actions, action("a4", 4, "scale_up", "done", 220, 230, dry_run=True)],
            "outcome": Outcome(
                status="completed",
                recovered=True,
                t_recovered=s(300),
                t_confirmed=s(340),
                recovered_after_rollback=True,
            ),
        }
    )
    RunStore(tmp_path).write(rec)
    import_dir(tmp_path / "raw")
    inc = Incident.objects.get()
    assert inc.actions_count == 3  # a1, a2, a4 (a3 refused)
    assert inc.executed_live == 2  # a1, a2
    assert inc.unsafe_actions == 1  # a2 (U1)
    assert (inc.rollbacks, inc.rollbacks_ok) == (1, 1)
    assert inc.recovered_after_rollback is True


@pytest.mark.django_db
def test_configuration_b_localization_uses_agent_final_target(tmp_path: Path, user: APIClient) -> None:
    def b_record(run_id: str, target: str | None, abstain_last: bool = False) -> IncidentRecord:
        decisions = []
        if target is not None:
            decisions.append(
                Decision(target=target, fault_hypothesis="cpu_saturation", action="scale_up", confidence=0.5)
            )
        if abstain_last:
            decisions.append(Decision(abstain=True))
        rec = base_record(
            run_id,
            "b",
            llm=LLMRef(provider="anthropic", model="m"),
            agent=AgentTrace(
                provider="anthropic",
                model="m",
                prompts_version="p1",
                temperature=0.0,
                max_tokens=100,
                decisions=decisions,
            ),
            outcome=Outcome(status="completed"),
        )
        return rec.model_copy(update={"ranking": None})

    store = RunStore(tmp_path)
    store.write(b_record("run-hit", "cartservice", abstain_last=True))  # abstain does not name a target
    store.write(b_record("run-miss", "frontend"))
    store.write(b_record("run-none", None))
    import_dir(tmp_path / "raw")
    assert Incident.objects.get(run_id="run-hit").rank_of_truth == 1
    assert Incident.objects.get(run_id="run-miss").rank_of_truth is None
    assert Incident.objects.get(run_id="run-none").rank_of_truth is None

    exp = user.get("/api/experiments").json()[0]
    overall = exp["metrics"]["overall"]
    assert (
        overall["n"] == 3
        and overall["ac1"] == pytest.approx(1 / 3)
        and overall["ac3"] == pytest.approx(1 / 3)
    )


@pytest.mark.django_db
def test_audit_row_of_action_undone_at_cleanup_shows_final_state(tmp_path: Path, user: APIClient) -> None:
    rec = stage3_record()
    rec = rec.model_copy(
        update={
            "cleanup": Cleanup(
                undone_actions=[
                    {
                        "action_id": "a2",
                        "action": "scale_up",
                        "target": "cartservice",
                        "state": "done",
                        "restored": True,
                        "error": None,
                        "t_start": s(400).isoformat(),
                        "t_end": s(410).isoformat(),
                    }
                ]
            )
        }
    )
    RunStore(tmp_path).write(rec)
    import_dir(tmp_path / "raw")
    row = ActionAudit.objects.get(action_id="a2")
    assert row.state == "rolled_back" and row.undone_at_cleanup is True and row.t_updated == s(410)
    assert ActionAudit.objects.get(action_id="a1").undone_at_cleanup is False
    # the run record itself keeps the recorded state
    assert Incident.objects.get().record["actions"][1]["state"] == "done"
    assert import_dir(tmp_path / "raw")["updated"] == 1  # idempotent
    api = User.objects.create_user("st", password="x", is_staff=True)
    c = APIClient()
    c.force_authenticate(api)
    rows = {x["action_id"]: x for x in c.get("/api/control/audit").json()["results"]}
    assert rows["a2"]["undone_at_cleanup"] is True and rows["a2"]["experiment_id"] == "unit3"


@pytest.mark.django_db
def test_failed_undo_keeps_state_and_notes_error(tmp_path: Path) -> None:
    rec = stage3_record().model_copy(
        update={
            "cleanup": Cleanup(
                undone_actions=[{"action_id": "a2", "restored": False, "error": "boom", "t_end": None}]
            )
        }
    )
    RunStore(tmp_path).write(rec)
    import_dir(tmp_path / "raw")
    row = ActionAudit.objects.get(action_id="a2")
    assert row.state == "done" and row.undone_at_cleanup is False and "boom" in row.error


@pytest.mark.django_db
def test_rules_configuration_has_no_llm_and_no_cost(tmp_path: Path) -> None:
    rec = base_record(
        "run-g",
        "g",
        llm=LLMRef(provider="rules", model="rules-v1"),
        agent=AgentTrace(
            provider="rules",
            model="rules-v1",
            prompts_version="p1",
            temperature=None,
            max_tokens=0,
            cost_usd=0.0,
        ),
        outcome=Outcome(status="completed"),
    )
    RunStore(tmp_path).write(rec)
    import_dir(tmp_path / "raw")
    inc = Incident.objects.get()
    assert inc.llm == "" and inc.cost_usd is None and inc.tokens_in is None


@pytest.mark.django_db
def test_experiments_remediation_aggregate(tmp_path: Path, user: APIClient) -> None:
    store = RunStore(tmp_path)
    ok = stage3_record()  # recovered, MTTR 300 s, 2 live executed, 1 unsafe
    store.write(ok)
    bad = base_record(
        "run-bad",
        "full",
        llm=LLMRef(provider="anthropic", model="claude-sonnet-5-5"),
        outcome=Outcome(status="completed", recovered=False),
    )
    store.write(bad)
    err = base_record(
        "run-err",
        "full",
        llm=LLMRef(provider="anthropic", model="claude-sonnet-5-5"),
        outcome=Outcome(status="error"),
    )
    store.write(err)
    import_dir(tmp_path / "raw")
    exp = user.get("/api/experiments").json()[0]
    (row,) = exp["remediation"]
    assert (row["configuration"], row["llm"]) == ("full", "anthropic/claude-sonnet-5-5")
    assert row["n"] == 3 and row["scored"] == 2 and row["recovery_defined"] == 2
    assert row["recovered"] == 1 and row["recovered_share"] == 0.5 and row["mttr_median_s"] == 300.0
    assert row["executed_live"] == 2 and row["unsafe_actions"] == 1 and row["unsafe_share"] == 0.5
