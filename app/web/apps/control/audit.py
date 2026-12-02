"""Action audit mirror: upsert of `ActionRecord`s from run records and from the actuator.

Precedence (one row per `action_id`):
- same source: the incoming version replaces the stored one, except that an older actuator version
  (a stale page) never overwrites a newer actuator row;
- actuator over record: only when the actuator's version is strictly newer (`t_updated`);
- record over actuator: when the record's version is at least as new (the record is the final,
  immutable account of the run and carries the rollbacks the actuator list does not expose).

`sync_actuator` pulls `GET /actions?since=<cursor>` page by page. The actuator filters on its row
`t_updated` (last transition), which its API does not return; the cursor here is the largest
timestamp visible in the returned rows, a lower bound of that `t_updated`, so `since=<cursor>` never
skips a changed row (rows at the cursor are re-read and come out `unchanged`). `since` is always
sent (the Unix epoch on the first sync), because only then does the actuator order by `t_updated`;
the cursor never moves backwards.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Literal

from django.db import IntegrityError, transaction
from pydantic import ValidationError

from apps.control.clients import ActuatorClient, ServiceUnavailable
from apps.control.models import ActionAudit, SyncCursor
from apps.control.serializers import ActionAuditSerializer
from apps.incidents.consumers import publish
from apps.incidents.models import Incident
from rcagent_core.schemas import ActionRecord, RollbackRecord

Source = Literal["record", "actuator"]
Outcome = Literal["created", "updated", "unchanged", "skipped"]
ACTUATOR_CURSOR = "actuator-actions"
# Sent on the first sync too: with `since` the actuator orders by t_updated (its sync order).
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
log = logging.getLogger(__name__)
SYNC_PAGE = 500
_COMPARED = (
    "run_id",
    "seq",
    "action",
    "target",
    "params",
    "state",
    "before",
    "after",
    "undo",
    "dry_run",
    "unsafe",
    "policy_check_seq",
    "t_requested",
    "t_done",
    "t_updated",
    "error",
    "rollback",
    "source",
)


class SyncError(Exception):
    """The actuator could not be read (unreachable or a non-2xx answer)."""


def _undo_time(undone: dict[str, Any] | None) -> datetime | None:
    """End of the cleanup undo of an action (`Cleanup.undone_actions` entry), when it is readable."""
    for key in ("t_end", "t_start"):
        raw = undone.get(key) if undone else None
        if isinstance(raw, str):
            try:
                t = datetime.fromisoformat(raw)
            except ValueError:
                continue
            return t if t.tzinfo else t.replace(tzinfo=UTC)
    return None


def last_change(
    rec: ActionRecord, rollback: RollbackRecord | None = None, undone: dict[str, Any] | None = None
) -> Any:
    stamps = [rec.t_requested, rec.t_before_recorded, rec.t_done, _undo_time(undone)]
    if rollback is not None:
        stamps += [rollback.t_start, rollback.t_end]
    return max(t for t in stamps if t is not None)


def _fields(
    rec: ActionRecord, source: Source, rollback: RollbackRecord | None, undone: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Row values of `rec`. `undone` = the action's `Cleanup.undone_actions` entry (record source only):
    the stand restore undid an action the remediation left applied, so its final state is `rolled_back`
    (and flagged `undone_at_cleanup`), not the `done` the action record still carries. An undo that did
    not restore keeps the recorded state and adds the reason to the error."""
    state, error, was_undone = rec.state, rec.error or "", False
    if undone is not None:
        if undone.get("restored"):
            state, was_undone = "rolled_back", True
        else:
            reason = undone.get("error") or "not restored"
            error = (error + "; " if error else "") + f"undo at cleanup failed: {reason}"
    fields: dict[str, Any] = {
        "run_id": rec.incident_id,
        "seq": rec.seq,
        "action": rec.action,
        "target": rec.target,
        "params": rec.params,
        "state": state,
        "before": rec.before,
        "after": rec.after,
        "undo": rec.undo,
        "dry_run": rec.dry_run,
        "unsafe": list(rec.unsafe),
        "policy_check_seq": rec.policy_check_seq,
        "t_requested": rec.t_requested,
        "t_done": rec.t_done,
        "t_updated": last_change(rec, rollback, undone),
        "error": error,
        "rollback": rollback.model_dump(mode="json") if rollback is not None else None,
        "source": source,
    }
    if source == "record":  # an actuator page does not know about cleanup: it never resets the flag
        fields["undone_at_cleanup"] = was_undone
    return fields


def upsert_action(
    rec: ActionRecord,
    source: Source,
    *,
    incident: Incident | None = None,
    rollback: RollbackRecord | None = None,
    undone: dict[str, Any] | None = None,
) -> tuple[ActionAudit, Outcome]:
    """Insert or update the audit row of `rec` following the precedence rules (module docstring)."""
    for attempt in range(2):
        try:
            with transaction.atomic():
                return _upsert(rec, source, incident, rollback, undone)
        except IntegrityError:  # a concurrent writer inserted the same action_id first
            if attempt:
                raise
    raise AssertionError("unreachable")


def _upsert(
    rec: ActionRecord,
    source: Source,
    incident: Incident | None,
    rollback: RollbackRecord | None,
    undone: dict[str, Any] | None,
) -> tuple[ActionAudit, Outcome]:
    new = _fields(rec, source, rollback, undone)
    row = ActionAudit.objects.select_for_update().filter(action_id=rec.action_id).first()
    if row is None:
        if incident is None:
            incident = _incident_of_run(rec.incident_id)
        return ActionAudit.objects.create(action_id=rec.action_id, incident=incident, **new), "created"

    if row.source == "record" and source == "actuator" and not new["t_updated"] > row.t_updated:
        return row, "skipped"  # the actuator wins over a record only when strictly newer
    if row.source == "actuator" and new["t_updated"] < row.t_updated:
        return row, "skipped"  # an older actuator page (or an older record) never overwrites newer
    if source == "actuator" and new["rollback"] is None:
        new["rollback"] = row.rollback  # the actuator list does not carry rollbacks; keep a known one
    changed = {k: v for k, v in new.items() if getattr(row, k) != v}
    if incident is not None and row.incident_id != incident.pk:
        # The same run id lives in several experiments (re-ranked copies carry the same actions): the
        # first linked incident keeps the row; only an unlinked row, or one of another run, is relinked.
        if row.incident is None or row.incident.run_id != incident.run_id:
            row.incident = incident
            changed["incident"] = incident
    elif row.incident_id is None:
        linked = _incident_of_run(rec.incident_id)
        if linked is not None:
            row.incident = linked
            changed["incident"] = linked
    if not changed:
        return row, "unchanged"
    for k, v in changed.items():
        setattr(row, k, v)
    row.save()
    return row, "updated"


def _incident_of_run(run_id: str) -> Incident | None:
    """The incident an actuator row of `run_id` belongs to: the earliest imported one (a run id may
    exist in several experiments, but a live run is imported once)."""
    return Incident.objects.filter(run_id=run_id).order_by("pk").first()


def import_record_actions(
    incident: Incident,
    actions: Iterable[ActionRecord],
    rollbacks: Iterable[RollbackRecord],
    undone_actions: Iterable[dict[str, Any]] = (),
) -> dict[str, int]:
    """Audit rows of one imported run record; also links earlier actuator rows of the run.

    `undone_actions` = `Cleanup.undone_actions`: actions the stand cleanup undid after the run; their
    rows show the final state (`rolled_back`, `undone_at_cleanup`) instead of the recorded `done`."""
    by_action = {rb.action_id: rb for rb in rollbacks}  # the last rollback of an action wins
    undone = {str(u.get("action_id")): u for u in undone_actions}
    stats = {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0}
    with transaction.atomic():
        for rec in actions:
            _, outcome = upsert_action(
                rec,
                "record",
                incident=incident,
                rollback=by_action.get(rec.action_id),
                undone=undone.get(rec.action_id),
            )
            stats[outcome] += 1
        ActionAudit.objects.filter(run_id=incident.run_id, incident__isnull=True).update(incident=incident)
    return stats


def serialize_row(row: ActionAudit) -> dict[str, Any]:
    return dict(ActionAuditSerializer(row).data)


def sync_actuator(client: ActuatorClient, page_size: int = SYNC_PAGE, max_pages: int = 100) -> dict[str, Any]:
    """Pull changed actions from the actuator since the stored cursor (idempotent).

    The cursor never moves backwards. A full page that does not advance it (more than `page_size`
    rows share the cursor timestamp) is logged and ends the sync; raise `--page-size` to get past it.
    """
    state, _ = SyncCursor.objects.get_or_create(name=ACTUATOR_CURSOR)
    cursor: datetime = state.cursor or EPOCH
    stats: dict[str, Any] = {"created": 0, "updated": 0, "unchanged": 0, "skipped": 0, "pages": 0}
    for _ in range(max_pages):
        try:
            resp = client.list_actions(since=cursor, limit=page_size)
        except ServiceUnavailable as exc:
            raise SyncError(str(exc)) from None
        if not resp.ok or not isinstance(resp.body, list):
            raise SyncError(resp.error_message())
        try:
            page = [ActionRecord.model_validate(item) for item in resp.body]
        except ValidationError as exc:
            raise SyncError(f"actuator returned an unexpected action shape: {exc}") from None
        stats["pages"] += 1
        changed_rows: list[ActionAudit] = []
        with transaction.atomic():
            for rec in page:
                row, outcome = upsert_action(rec, "actuator")
                stats[outcome] += 1
                if outcome in ("created", "updated"):
                    changed_rows.append(row)
        for row in changed_rows:
            publish("action.updated", {"action": serialize_row(row)})
        new_cursor = max([cursor, *(last_change(r) for r in page)])
        advanced = new_cursor > cursor
        cursor = new_cursor
        if len(page) < page_size:
            break
        if not advanced:
            log.warning(
                "sync_audit: a full page of %d rows did not advance the cursor %s; stopping (raise the "
                "page size)",
                page_size,
                cursor.isoformat(),
            )
            stats["stalled"] = True
            break
    if cursor not in (EPOCH, state.cursor):
        state.cursor = cursor
        state.save(update_fields=["cursor", "updated_at"])
    stats["cursor"] = cursor.isoformat() if cursor != EPOCH else None
    return stats
