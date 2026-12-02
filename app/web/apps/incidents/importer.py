"""Import IncidentRecord JSON files into the database (idempotent by (experiment_id, run_id)).

Besides the incident header, the record's actions land in the action audit (`ActionAudit`,
source "record"). Stage 2 records have no agent/actions: the Stage 3 columns stay empty/null.
"""

from __future__ import annotations

from pathlib import Path

from django.db import transaction
from pydantic import ValidationError

from apps.control.audit import import_record_actions
from apps.incidents.localization import localization_metrics
from apps.incidents.models import Incident
from rcagent_core.schemas import IncidentRecord, remediation_counts_for, remediation_metrics_for


def llm_label(record: IncidentRecord) -> str:
    """`<provider>/<model>` of the run's LLM ("" without an LLM).

    Configuration (g) is rules-only: its trace names the rule engine ("rules/rules-v1"), which is not
    an LLM, so it has no LLM label (the UI shows a dash) and no LLM cost.
    """
    if record.configuration == "g":
        return ""
    if record.llm is not None:
        return f"{record.llm.provider}/{record.llm.model}"
    if record.agent is not None:
        return f"{record.agent.provider}/{record.agent.model}"
    return ""


def incident_from_record(record: IncidentRecord, source_path: str = "") -> Incident:
    m = localization_metrics(record)  # (b): the agent's final target as a ranking of length 1
    rm = remediation_metrics_for(record)
    counts = remediation_counts_for(record)  # integer counts; shares are derived from them
    top3 = [r.service for r in (record.ranking.ranks[:3] if record.ranking else [])]
    agent = record.agent if record.configuration != "g" else None  # (g): no LLM spend to report
    return Incident(
        run_id=record.run_id,
        experiment_id=record.experiment_id,
        configuration=record.configuration,
        seq=record.seq,
        seed=record.seed,
        scenario_id=record.scenario.id,
        fault_type=record.scenario.fault_type,
        target=record.scenario.target,
        llm=llm_label(record),
        mode=record.mode or "",
        t_created=record.t_created,
        t_inject=record.ground_truth.t_inject if record.ground_truth else None,
        t_detect=record.detection.t_detect if record.detection else None,
        trigger=record.detection.trigger if record.detection else "",
        detection_latency_s=m.detection_latency_s,
        rank_of_truth=m.rank_of_truth,
        top3=top3,
        outcome_status=record.outcome.status,
        recovered=rm.recovered,
        t_recovered=record.outcome.t_recovered,
        t_confirmed=record.outcome.t_confirmed if rm.recovered else None,
        mttr_s=rm.mttr_s,
        escalated=record.outcome.escalated,
        escalation_reason=(record.outcome.escalation_reason or "")[:240],
        actions_count=counts.executed,
        executed_live=counts.executed_live,
        unsafe_actions=counts.unsafe,
        collateral_actions=counts.u2,
        rollbacks=counts.rollbacks,
        rollbacks_ok=counts.rollbacks_ok,
        recovered_after_rollback=record.outcome.recovered_after_rollback,
        cost_usd=agent.cost_usd if agent is not None else None,
        tokens_in=agent.tokens_in if agent is not None else None,
        tokens_out=agent.tokens_out if agent is not None else None,
        record=record.model_dump(mode="json"),
        schema_version=record.schema_version,
        source_path=source_path,
    )


def import_file(path: Path) -> tuple[Incident, bool]:
    """Returns (incident, created). An existing (experiment_id, run_id) is updated in place (records
    are immutable, so an update only ever happens when the importer itself changed). The same run id
    in another experiment (e.g. a re-ranked copy) is a separate incident."""
    record = IncidentRecord.model_validate_json(path.read_text(encoding="utf-8"))
    fresh = incident_from_record(record, str(path))
    with transaction.atomic():
        existing = Incident.objects.filter(experiment_id=record.experiment_id, run_id=record.run_id).first()
        if existing is None:
            fresh.save()
            incident, created = fresh, True
        else:
            for f in Incident._meta.fields:
                if f.name in ("id", "imported_at"):
                    continue
                setattr(existing, f.name, getattr(fresh, f.name))
            existing.save()
            incident, created = existing, False
        import_record_actions(
            incident,
            record.actions,
            record.rollbacks,
            record.cleanup.undone_actions if record.cleanup else (),
        )
    return incident, created


def import_dir(raw_dir: Path) -> dict[str, int]:
    created = updated = skipped = 0
    for path in sorted(raw_dir.glob("*/*.json")):
        if path.parent.name.startswith(".") or path.parent.name == "stand":  # state files / stand checks
            skipped += 1
            continue
        try:
            _, was_created = import_file(path)
        except ValidationError:
            skipped += 1  # not an IncidentRecord (or an older schema); never crash the import
            continue
        created += int(was_created)
        updated += int(not was_created)
    return {"created": created, "updated": updated, "skipped": skipped}
