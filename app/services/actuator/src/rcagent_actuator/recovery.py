"""Crash recovery at actuator startup (ARCHITECTURE.md §9, "Відмовостійкість контуру").

An action is persisted as `executing` BEFORE its first cluster write, and a rollback writes the audit
event `rollback_started` BEFORE its first undo write, so after a crash the rows to reconcile are known
exactly. Each is reconciled with the live cluster:

- `requested` → `refused`, "before_unavailable: interrupted before 'before' was recorded"
  (cluster not consulted);
- `before_recorded` → `failed`, "interrupted before execution" (cluster not consulted);
- `executing`, cluster matches the action's target → `done` (after = observed state);
- `executing`, cluster untouched (`Action.untouched`) → `failed`, "interrupted, state unchanged";
- `executing`, neither, undo exists → undo, `rolled_back`, "recovered on startup";
- `executing`, neither, no undo (restart_pod) → `failed`, "interrupted, partial state, no undo";
- `executing` with an audited `rollback_started` (a previous recovery died during its undo) → the
  undo is finished without re-judging, `rolled_back`;
- done/failed with an audited `rollback_started` but no stored rollback record → the (idempotent)
  undo runs again, `rolled_back`.

The action itself is never re-executed. Every outcome is a compare-and-set transition with its audit
event, so re-running recovery is a no-op once the rows are closed. If the cluster cannot even be
compared (an exception while reading it, e.g. the API server is unreachable), the row stays open and
is retried (the service answers 503 on `POST /actions` meanwhile and retries recovery of exactly
those rows on each `POST /actions`, see app.py). A failed UNDO is different: `run_undo` catches it,
and the row is closed as `rolled_back` with `RollbackRecord.restored=False` and the error — it is not
retried automatically (U3 territory); `POST /actions/{id}/rollback?retry=true` runs the idempotent
undo again as a new attempt (app.py).

`run_undo` and a rollout wait timeout: every undo makes all its writes first and waits for the
rollout last (`RolloutError`). A timed-out wait therefore means the spec was already written, so
`restored` is re-judged best-effort as `matches_before` (a fresh read of the cluster); if the spec is
back at "before", the result is `restored=True` with `error` = "undo rollout wait timed out (spec
restored): …" and `after.note` = "rollout wait timed out". Any other exception (a write failed, the
API server unreachable) stays `restored=False`, "undo failed: …": for traffic_limit a matching
ConfigMap without the proxy restart would be a false "restored".

`done` after recovery means the action's write was committed (e.g. `spec.replicas` patched), not that
the new pods are Ready: readiness is not re-awaited here; the SLO verification of the brain covers it.

Single-instance assumption: recovery runs before the API serves requests and treats every open row
as abandoned by a dead process. That holds only with ONE actuator process per database (compose:
a single replica; in Kubernetes: `replicas: 1` with strategy `Recreate`, never a rolling update with
two pods overlapping). A second live instance's in-flight action would otherwise be "recovered".
The compare-and-set transitions keep the database consistent even then, but the cluster could see
an undo racing an execute.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from contextlib import AbstractContextManager, nullcontext

from rcagent_actuator import ERR_BEFORE_UNAVAILABLE
from rcagent_actuator.actions import Action
from rcagent_actuator.k8s import RolloutError
from rcagent_actuator.state import ActionStore, StateConflictError, utcnow
from rcagent_core.logging import get_logger
from rcagent_core.schemas import ActionName, ActionRecord, RollbackRecord

log = get_logger(__name__)

ERR_NOT_RECORDED = f"{ERR_BEFORE_UNAVAILABLE} interrupted before 'before' was recorded"
ERR_BEFORE_EXECUTION = "interrupted before execution"
ERR_UNCHANGED = "interrupted, state unchanged"
ERR_PARTIAL_NO_UNDO = "interrupted, partial state, no undo"
ERR_RECOVERED = "recovered on startup"
NOTE_ALREADY_BEFORE = "already at before"
NOTE_WAIT_TIMEOUT = "rollout wait timed out"
ERR_UNDO_FAILED = "undo failed:"
ERR_UNDO_WAIT_TIMEOUT = "undo rollout wait timed out (spec restored):"


def run_undo(rec: ActionRecord, action: Action) -> RollbackRecord:
    """Undo one action and report whether the cluster is back at "before" (`restored`).

    If the cluster is untouched (`Action.untouched`: at "before" and nothing pending, e.g. no proxy
    restart owed), no write is made (`after.note` = "already at before"); otherwise the undo runs and
    `restored` = `matches_before` afterwards.
    A dry-run action has nothing to undo. A `RolloutError` (the final rollout wait timed out, all
    writes done) re-judges `restored` = `matches_before` best-effort (module docstring); any other
    exception is `restored=False` with the error. Every undo is idempotent, so a repeated call after
    a partial undo is safe.
    """
    t_start = utcnow()
    if rec.dry_run:
        return RollbackRecord(action_id=rec.action_id, t_start=t_start, t_end=utcnow(), restored=True)
    try:
        if action.untouched(rec.target, rec.before):
            return RollbackRecord(
                action_id=rec.action_id,
                t_start=t_start,
                t_end=utcnow(),
                restored=True,
                after={"note": NOTE_ALREADY_BEFORE},
            )
        after = action.undo(rec.target, rec.before, rec.after)
        restored = action.matches_before(rec.target, rec.before)
        error = None
    except RolloutError as exc:
        restored = _matches_before(action, rec)
        after = {"note": NOTE_WAIT_TIMEOUT}
        error = f"{ERR_UNDO_WAIT_TIMEOUT if restored else ERR_UNDO_FAILED} {exc}"
        log.error("undo_wait_timeout", action_id=rec.action_id, restored=restored, error=str(exc))
    except Exception as exc:
        after, restored, error = {}, False, f"{ERR_UNDO_FAILED} {exc}"
        log.error("undo_failed", action_id=rec.action_id, error=str(exc))
    return RollbackRecord(
        action_id=rec.action_id,
        t_start=t_start,
        t_end=utcnow(),
        restored=restored,
        after=after,
        error=error,
    )


def _matches_before(action: Action, rec: ActionRecord) -> bool:
    try:
        return action.matches_before(rec.target, rec.before)
    except Exception as exc:  # cannot even read the cluster: not restored
        log.error("undo_recheck_failed", action_id=rec.action_id, error=str(exc))
        return False


def _recover_executing(store: ActionStore, rec: ActionRecord, action: Action) -> ActionRecord:
    target, params, before = rec.target, rec.params, rec.before
    undo_was_started = any(e.to_state == "rollback_started" for e in store.audit(rec.action_id))
    if undo_was_started and rec.undo is not None:
        # An earlier recovery decided to undo and died part-way: finish the undo, do not re-judge
        # (a half-done undo can look like the action's target state).
        store.audit_event(rec.action_id, "rollback", "rollback_resumed", {"reason": ERR_RECOVERED})
    else:
        if action.matches_after(target, params, before):
            observed = action.record_before(target, params)  # read-only view of the current state
            return store.transition(rec.action_id, "executing", "done", after=observed, t_done=utcnow())
        if action.untouched(target, before):
            return store.transition(
                rec.action_id, "executing", "failed", error=ERR_UNCHANGED, t_done=utcnow()
            )
        if rec.undo is None:
            return store.transition(
                rec.action_id, "executing", "failed", error=ERR_PARTIAL_NO_UNDO, t_done=utcnow()
            )
        store.audit_event(rec.action_id, "rollback", "rollback_started", {"reason": ERR_RECOVERED})
    rollback = run_undo(rec, action)
    return store.transition(
        rec.action_id,
        "executing",
        "rolled_back",
        error=ERR_RECOVERED if rollback.error is None else f"{ERR_RECOVERED}; {rollback.error}",
        rollback=rollback,
        t_done=utcnow(),
    )


def _recover_one(store: ActionStore, rec: ActionRecord, actions: Mapping[ActionName, Action]) -> ActionRecord:
    if rec.state == "requested":
        return store.transition(
            rec.action_id, "requested", "refused", error=ERR_NOT_RECORDED, t_done=utcnow()
        )
    if rec.state == "before_recorded":
        return store.transition(
            rec.action_id, "before_recorded", "failed", error=ERR_BEFORE_EXECUTION, t_done=utcnow()
        )
    return _recover_executing(store, rec, actions[rec.action])


def _finish_rollback(store: ActionStore, rec: ActionRecord, action: Action) -> ActionRecord:
    store.audit_event(rec.action_id, "rollback", "rollback_resumed", {"reason": ERR_RECOVERED})
    rollback = run_undo(rec, action)
    return store.transition(rec.action_id, rec.state, "rolled_back", rollback=rollback)


def unrecovered(store: ActionStore) -> set[str]:
    """Ids of the rows recovery has to reconcile: open actions and interrupted rollbacks."""
    return {r.action_id for r in store.open_actions()} | {r.action_id for r in store.pending_rollbacks()}


def recover(
    store: ActionStore,
    actions: Mapping[ActionName, Action],
    only: Collection[str] | None = None,
    hold: Callable[[str], AbstractContextManager[None]] | None = None,
) -> list[ActionRecord]:
    """Close every open action and finish every interrupted rollback; returns the changed records.

    `only`: restrict to these action ids (the lazy retry of a failed startup recovery must not touch
    rows of actions in flight in this process). `hold(target)`: a lock held around each row (the
    service's per-target lock)."""
    changed: list[ActionRecord] = []
    work = [(rec, False) for rec in store.open_actions()] + [(rec, True) for rec in store.pending_rollbacks()]
    for rec, is_rollback in work:
        if only is not None and rec.action_id not in only:
            continue
        try:
            with hold(rec.target) if hold is not None else nullcontext():
                out = _recover_row(store, rec, actions, is_rollback)
        except StateConflictError:
            continue  # closed concurrently
        except Exception as exc:
            log.error("recovery_failed", action_id=rec.action_id, state=rec.state, error=str(exc))
            continue
        log.warning("action_recovered", action_id=out.action_id, state=out.state, error=out.error)
        changed.append(out)
    return changed


def _recover_row(
    store: ActionStore, rec: ActionRecord, actions: Mapping[ActionName, Action], is_rollback: bool
) -> ActionRecord:
    """One row, re-checked first: under the lock it may have been closed since it was listed."""
    current = store.get(rec.action_id)
    if current is None or current.state != rec.state:
        raise StateConflictError(f"action {rec.action_id} changed since it was listed")
    if is_rollback:
        if store.get_rollback(rec.action_id) is not None:
            raise StateConflictError(f"rollback of {rec.action_id} finished since it was listed")
        return _finish_rollback(store, current, actions[current.action])
    return _recover_one(store, current, actions)
