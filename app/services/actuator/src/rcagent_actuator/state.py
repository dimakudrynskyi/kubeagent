"""Persistent state of the actuator: action rows with a checked state machine, the kill switch and an
append-only audit log (SQLAlchemy 2; SQLite in dev, Postgres in compose).

Guarantees (material for the security / fault-tolerance subsection):

- Every state change is a compare-and-set (`UPDATE ... WHERE action_id = :id AND state = :from`) and
  is legal only along `LEGAL_TRANSITIONS`; anything else raises before the database is touched.
- The audit event of a transition (and of a kill-switch change) is written in the same database
  transaction as the change itself: there is no state without its audit record and vice versa.
- `(incident_id, seq)` is unique (the idempotency key of `ActionRequest`).
- The audit table is append-only: the store has no update/delete for it, and database triggers
  (SQLite; PostgreSQL incl. TRUNCATE) abort any UPDATE or DELETE of audit rows.
"""

from __future__ import annotations

import builtins
import os
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict
from pydantic_core import to_jsonable_python
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Dialect,
    Integer,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    create_engine,
    select,
    text,
    update,
)
from sqlalchemy.exc import DatabaseError, IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from rcagent_core.logging import get_logger
from rcagent_core.schemas import (
    EXECUTED_STATES,
    ActionRecord,
    ActionRequest,
    ActionState,
    RollbackRecord,
)

log = get_logger(__name__)

# The action state machine (ARCHITECTURE.md §8). `failed -> rolled_back` additionally requires an
# undo spec; `executing -> rolled_back` is taken only by crash recovery; `rolled_back -> rolled_back`
# is a retry of an undo whose stored RollbackRecord has `restored=False` (`POST
# /actions/{id}/rollback?retry=true`): the row's rollback becomes the new attempt, and every attempt
# keeps its own audit event (with its RollbackRecord), so the audit stays append-only.
LEGAL_TRANSITIONS: frozenset[tuple[ActionState, ActionState]] = frozenset(
    {
        ("requested", "refused"),
        ("requested", "before_recorded"),
        ("before_recorded", "executing"),
        ("before_recorded", "done"),  # dry-run only
        ("before_recorded", "failed"),  # crash recovery: interrupted before execution
        ("executing", "done"),
        ("executing", "failed"),
        ("executing", "rolled_back"),  # crash recovery: partial state undone
        ("done", "rolled_back"),
        ("failed", "rolled_back"),  # only when an undo exists
        ("rolled_back", "rolled_back"),  # retry of a failed undo (stored rollback not restored)
    }
)
OPEN_STATES: tuple[ActionState, ...] = ("requested", "before_recorded", "executing")
DEFAULT_LIST_LIMIT = 500

# Columns a transition may set, by `ActionRecord` field name.
_FIELD_COLUMNS = {
    "before": "before",
    "after": "after",
    "undo": "undo_json",
    "error": "error",
    "dry_run": "dry_run",
    "t_before_recorded": "t_before_recorded",
    "t_done": "t_done",
    "rollback": "rollback_json",
}

KILL_SWITCH_ENV = "KILL_SWITCH"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


class IllegalTransitionError(ValueError):
    """The (from, to) pair is not in the state machine."""


class StateConflictError(RuntimeError):
    """Compare-and-set failed: the row is not in the expected `from_state`."""


class DuplicateKeyError(RuntimeError):
    """An action with the same `(incident_id, seq)` already exists."""


class ActionNotFoundError(KeyError):
    pass


def utcnow() -> datetime:
    return datetime.now(UTC)


class UTCDateTime(TypeDecorator[datetime]):
    """Timezone-aware UTC datetimes on every backend (SQLite drops tzinfo)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime; the actuator stores UTC-aware timestamps only")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    pass


class ActionRow(Base):
    __tablename__ = "actuator_action"
    __table_args__ = (UniqueConstraint("incident_id", "seq", name="uq_actuator_action_incident_seq"),)

    action_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    incident_id: Mapped[str] = mapped_column(String(128), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    action: Mapped[str] = mapped_column(String(32))
    target: Mapped[str] = mapped_column(String(128))
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    state: Mapped[str] = mapped_column(String(32), index=True)
    before: Mapped[dict[str, Any]] = mapped_column(JSON)
    after: Mapped[dict[str, Any]] = mapped_column(JSON)
    undo_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    t_requested: Mapped[datetime] = mapped_column(UTCDateTime)
    t_before_recorded: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    t_done: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    policy_check_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    unsafe: Mapped[list[str]] = mapped_column(JSON)
    request_json: Mapped[dict[str, Any]] = mapped_column(JSON)  # the ActionRequest as first received
    rollback_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # RollbackRecord
    t_updated: Mapped[datetime] = mapped_column(UTCDateTime, index=True)  # last transition (sync cursor)


class AuditEvent(Base):
    """Append-only audit log: one row per state transition, kill-switch change and rollback start."""

    __tablename__ = "actuator_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    t: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    kind: Mapped[str] = mapped_column(String(32))  # action | kill_switch | rollback
    action_id: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    from_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_state: Mapped[str] = mapped_column(String(32))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON)


class KillSwitchRow(Base):
    __tablename__ = "actuator_kill_switch"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str] = mapped_column(Text)
    changed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    changed_by: Mapped[str] = mapped_column(String(128))


class KillSwitchState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    reason: str = ""
    changed_at: datetime | None = None
    changed_by: str | None = None
    env_override: bool = False  # KILL_SWITCH=1 in the environment forces `enabled`


class AuditEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    t: datetime
    kind: str
    action_id: str | None
    from_state: str | None
    to_state: str
    detail: dict[str, Any]


_SQLITE_APPEND_ONLY = (
    "CREATE TRIGGER IF NOT EXISTS actuator_audit_no_update BEFORE UPDATE ON actuator_audit "
    "BEGIN SELECT RAISE(ABORT, 'actuator_audit is append-only'); END",
    "CREATE TRIGGER IF NOT EXISTS actuator_audit_no_delete BEFORE DELETE ON actuator_audit "
    "BEGIN SELECT RAISE(ABORT, 'actuator_audit is append-only'); END",
)
# PostgreSQL ≥ 14 (`CREATE OR REPLACE TRIGGER`); compose runs 16. TRUNCATE bypasses row triggers, so
# it gets its own statement-level trigger. No `%` or `:name` in the text: both are bind syntax.
_POSTGRES_APPEND_ONLY = (
    "CREATE OR REPLACE FUNCTION actuator_audit_append_only() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "BEGIN RAISE EXCEPTION USING MESSAGE = 'actuator_audit is append-only, ' || TG_OP || ' denied'; "
    "END $$",
    "CREATE OR REPLACE TRIGGER actuator_audit_no_update_delete BEFORE UPDATE OR DELETE ON actuator_audit "
    "FOR EACH ROW EXECUTE FUNCTION actuator_audit_append_only()",
    "CREATE OR REPLACE TRIGGER actuator_audit_no_truncate BEFORE TRUNCATE ON actuator_audit "
    "FOR EACH STATEMENT EXECUTE FUNCTION actuator_audit_append_only()",
)


def append_only_ddl(dialect: str) -> tuple[str, ...]:
    """Idempotent DDL that makes the audit table append-only on `dialect` (empty if unsupported)."""
    return {"sqlite": _SQLITE_APPEND_ONLY, "postgresql": _POSTGRES_APPEND_ONLY}.get(dialect, ())


def engine_kwargs(url: str, schema: str | None = None) -> dict[str, Any]:
    """`create_engine` options per backend. PostgreSQL: the tables live in `schema` (search_path),
    so the actuator can share the control-plane database without touching Django's tables."""
    kwargs: dict[str, Any] = {}
    if url.startswith("sqlite"):
        # FastAPI runs sync endpoints in a thread pool; serialise writers with a busy timeout.
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
        if url in ("sqlite://", "sqlite:///:memory:"):
            kwargs["poolclass"] = StaticPool  # one shared in-memory database (tests)
    elif url.startswith("postgresql"):
        kwargs["pool_pre_ping"] = True  # survive a postgres container restart
        if schema:
            kwargs["connect_args"] = {"options": f"-csearch_path={schema}"}
    return kwargs


def kill_switch_env() -> bool:
    return os.environ.get(KILL_SWITCH_ENV, "").strip().lower() in _TRUTHY


def _jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return to_jsonable_python(value)


def _to_record(row: ActionRow) -> ActionRecord:
    return ActionRecord.model_validate(
        {
            "action_id": row.action_id,
            "incident_id": row.incident_id,
            "seq": row.seq,
            "action": row.action,
            "target": row.target,
            "params": row.params,
            "state": row.state,
            "before": row.before,
            "after": row.after,
            "undo": row.undo_json,
            "t_requested": row.t_requested,
            "t_before_recorded": row.t_before_recorded,
            "t_done": row.t_done,
            "error": row.error,
            "dry_run": row.dry_run,
            "policy_check_seq": row.policy_check_seq,
            "unsafe": row.unsafe,
        }
    )


class ActionStore:
    def __init__(self, url: str, schema: str | None = None) -> None:
        """`schema` is used on PostgreSQL only (created if missing); SQLite ignores it."""
        self.engine = create_engine(url, **engine_kwargs(url, schema))
        dialect = self.engine.dialect.name
        if dialect == "postgresql" and schema:
            if not schema.isidentifier():
                raise ValueError(f"invalid schema name {schema!r}")
            with self.engine.begin() as conn:
                conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
        Base.metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            for ddl in append_only_ddl(dialect):
                conn.execute(text(ddl))
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _audit(
        session: Session,
        kind: str,
        to_state: str,
        *,
        action_id: str | None = None,
        from_state: str | None = None,
        detail: dict[str, Any] | None = None,
        t: datetime | None = None,
    ) -> None:
        session.add(
            AuditEvent(
                t=t or utcnow(),
                kind=kind,
                action_id=action_id,
                from_state=from_state,
                to_state=to_state,
                detail=_jsonable(detail or {}),
            )
        )

    def ping(self) -> bool:
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception:
            return False
        return True

    # ------------------------------------------------------------------ actions

    def get(self, action_id: str) -> ActionRecord | None:
        with self._sessions() as s:
            row = s.get(ActionRow, action_id)
            return None if row is None else _to_record(row)

    def get_by_key(self, incident_id: str, seq: int) -> ActionRecord | None:
        with self._sessions() as s:
            row = s.scalars(
                select(ActionRow).where(ActionRow.incident_id == incident_id, ActionRow.seq == seq)
            ).one_or_none()
            return None if row is None else _to_record(row)

    def get_request(self, action_id: str) -> ActionRequest | None:
        with self._sessions() as s:
            row = s.get(ActionRow, action_id)
            return None if row is None else ActionRequest.model_validate(row.request_json)

    def get_rollback(self, action_id: str) -> RollbackRecord | None:
        with self._sessions() as s:
            row = s.get(ActionRow, action_id)
            if row is None or row.rollback_json is None:
                return None
            return RollbackRecord.model_validate(row.rollback_json)

    def insert(self, request: ActionRequest, action_id: str | None = None) -> ActionRecord:
        """New row in state `requested` (+ its audit event); `DuplicateKeyError` if the key exists."""
        now = utcnow()
        row = ActionRow(
            action_id=action_id or uuid.uuid4().hex,
            incident_id=request.incident_id,
            seq=request.seq,
            action=request.action,
            target=request.target,
            params=_jsonable(request.params),
            state="requested",
            before={},
            after={},
            undo_json=None,
            t_requested=now,
            dry_run=False,
            unsafe=[],
            request_json=request.model_dump(mode="json"),
            t_updated=now,
        )
        try:
            with self._sessions.begin() as s:
                s.add(row)
                s.flush()
                self._audit(
                    s,
                    "action",
                    "requested",
                    action_id=row.action_id,
                    detail={"request": request.model_dump(mode="json")},
                    t=now,
                )
        except DatabaseError as exc:
            # IntegrityError on the unique key; some drivers report it as a plain DatabaseError
            # under concurrent writers, so the key is re-checked instead of trusting the class.
            if isinstance(exc, IntegrityError) or self.get_by_key(request.incident_id, request.seq):
                msg = f"action ({request.incident_id}, {request.seq}) already exists"
                raise DuplicateKeyError(msg) from exc
            raise
        rec = _to_record(row)
        log.info(
            "action_transition",
            action_id=rec.action_id,
            incident_id=rec.incident_id,
            seq=rec.seq,
            action=rec.action,
            target=rec.target,
            from_state=None,
            to_state="requested",
        )
        return rec

    def transition(
        self, action_id: str, from_state: ActionState, to_state: ActionState, **fields: Any
    ) -> ActionRecord:
        """Compare-and-set `from_state -> to_state`, setting `fields` (ActionRecord names, plus
        `rollback`), with the audit event in the same transaction."""
        if (from_state, to_state) not in LEGAL_TRANSITIONS:
            raise IllegalTransitionError(f"{from_state} -> {to_state} is not a legal transition")
        unknown = set(fields) - set(_FIELD_COLUMNS)
        if unknown:
            raise TypeError(f"unknown transition fields: {sorted(unknown)}")
        now = utcnow()
        values: dict[str, Any] = {"state": to_state, "t_updated": now}
        for name, value in fields.items():
            col = _FIELD_COLUMNS[name]
            values[col] = value if isinstance(value, datetime) else _jsonable(value)
        with self._sessions.begin() as s:
            row = s.get(ActionRow, action_id)
            if row is None:
                raise ActionNotFoundError(action_id)
            if row.state != from_state:
                raise StateConflictError(f"action {action_id} is {row.state}, expected {from_state}")
            if from_state == "failed" and to_state == "rolled_back" and row.undo_json is None:
                raise IllegalTransitionError(
                    f"failed -> rolled_back needs an undo; action {action_id} has none"
                )
            if from_state == to_state == "rolled_back" and (
                row.undo_json is None or (row.rollback_json or {}).get("restored") is not False
            ):
                raise IllegalTransitionError(
                    f"rolled_back -> rolled_back (undo retry) needs an undo and a stored rollback with "
                    f"restored=False; action {action_id} has neither"
                )
            result = s.execute(
                update(ActionRow)
                .where(ActionRow.action_id == action_id, ActionRow.state == from_state)
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            if result.rowcount != 1:  # type: ignore[attr-defined]
                raise StateConflictError(f"action {action_id} changed concurrently (expected {from_state})")
            self._audit(
                s,
                "action",
                to_state,
                action_id=action_id,
                from_state=from_state,
                detail={k: _jsonable(v) for k, v in fields.items()},
                t=now,
            )
            s.expire(row)
            rec = _to_record(s.get_one(ActionRow, action_id))
        log.info(
            "action_transition",
            action_id=action_id,
            incident_id=rec.incident_id,
            seq=rec.seq,
            action=rec.action,
            target=rec.target,
            from_state=from_state,
            to_state=to_state,
            error=rec.error,
            dry_run=rec.dry_run,
        )
        return rec

    def audit_event(
        self, action_id: str | None, kind: str, to_state: str, detail: dict[str, Any] | None = None
    ) -> None:
        """A standalone audit event (e.g. `rollback_started`) that is not a state transition."""
        with self._sessions.begin() as s:
            self._audit(s, kind, to_state, action_id=action_id, detail=detail)
        log.info("audit_event", action_id=action_id, kind=kind, audit=to_state)

    def rollback_attempts(self, action_id: str) -> int:
        """Rollback attempts recorded in the audit (transitions into `rolled_back`)."""
        with self._sessions() as s:
            q = select(AuditEvent.id).where(
                AuditEvent.action_id == action_id,
                AuditEvent.kind == "action",
                AuditEvent.to_state == "rolled_back",
            )
            return len(s.scalars(q).all())

    def count_executed(self, incident_id: str) -> int:
        """Live actions of the incident that reached execution: state in `EXECUTED_STATES` (done,
        failed, rolled_back), not dry-run (neither recorded as dry-run nor requested in mode dry-run,
        so a dry-run request that failed validation is not counted either). The N_max denominator."""
        with self._sessions() as s:
            rows = s.scalars(
                select(ActionRow).where(
                    ActionRow.incident_id == incident_id,
                    ActionRow.state.in_(sorted(EXECUTED_STATES)),
                    ActionRow.dry_run.is_(False),
                )
            ).all()
            return sum(1 for r in rows if (r.request_json or {}).get("mode") != "dry-run")

    def open_actions(self) -> builtins.list[ActionRecord]:
        """Rows a crash may have interrupted: `executing`, `before_recorded` that never started and
        `requested` whose "before" was never recorded."""
        with self._sessions() as s:
            rows = s.scalars(
                select(ActionRow).where(ActionRow.state.in_(OPEN_STATES)).order_by(ActionRow.t_requested)
            ).all()
            return [_to_record(r) for r in rows]

    def pending_rollbacks(self) -> builtins.list[ActionRecord]:
        """Rows in done/failed with an audited `rollback_started` but no stored RollbackRecord: the
        process died during an undo started by `POST /actions/{id}/rollback`."""
        with self._sessions() as s:
            started = select(AuditEvent.action_id).where(
                AuditEvent.kind == "rollback", AuditEvent.to_state == "rollback_started"
            )
            rows = s.scalars(
                select(ActionRow)
                .where(
                    ActionRow.state.in_(("done", "failed")),
                    ActionRow.rollback_json.is_(None),
                    ActionRow.action_id.in_(started),
                )
                .order_by(ActionRow.t_requested)
            ).all()
            return [_to_record(r) for r in rows]

    def audit(self, action_id: str | None = None) -> builtins.list[AuditEntry]:
        with self._sessions() as s:
            q = select(AuditEvent).order_by(AuditEvent.id)
            if action_id is not None:
                q = q.where(AuditEvent.action_id == action_id)
            return [
                AuditEntry(
                    id=e.id,
                    t=e.t,
                    kind=e.kind,
                    action_id=e.action_id,
                    from_state=e.from_state,
                    to_state=e.to_state,
                    detail=e.detail,
                )
                for e in s.scalars(q).all()
            ]

    # ------------------------------------------------------------------ kill switch

    def kill_switch(self) -> KillSwitchState:
        """Persisted state; env `KILL_SWITCH=1` forces `enabled` regardless of the database."""
        with self._sessions() as s:
            row = s.get(KillSwitchRow, 1)
            state = (
                KillSwitchState(enabled=False)
                if row is None
                else KillSwitchState(
                    enabled=row.enabled,
                    reason=row.reason,
                    changed_at=row.changed_at,
                    changed_by=row.changed_by,
                )
            )
        if kill_switch_env():
            state.enabled = True
            state.env_override = True
            state.reason = state.reason or f"env {KILL_SWITCH_ENV}=1"
        return state

    def set_kill_switch(self, enabled: bool, reason: str, changed_by: str) -> KillSwitchState:
        now = utcnow()
        with self._sessions.begin() as s:
            row = s.get(KillSwitchRow, 1)
            previous = None if row is None else row.enabled
            if row is None:
                row = KillSwitchRow(
                    id=1, enabled=enabled, reason=reason, changed_at=now, changed_by=changed_by
                )
                s.add(row)
            else:
                row.enabled, row.reason, row.changed_at, row.changed_by = enabled, reason, now, changed_by
            self._audit(
                s,
                "kill_switch",
                "on" if enabled else "off",
                from_state=None if previous is None else ("on" if previous else "off"),
                detail={"reason": reason, "changed_by": changed_by},
                t=now,
            )
        log.warning("kill_switch_changed", enabled=enabled, reason=reason, changed_by=changed_by)
        return self.kill_switch()

    # ------------------------------------------------------------------ listing (last: shadows `list`)

    def list(
        self, incident_id: str | None = None, since: datetime | None = None, limit: int = DEFAULT_LIST_LIMIT
    ) -> builtins.list[ActionRecord]:
        """At most `limit` actions, oldest first. With `since` (a sync cursor) only rows whose last
        transition is at or after it, ordered by that transition time, so a page never skips rows."""
        with self._sessions() as s:
            q = select(ActionRow)
            if incident_id is not None:
                q = q.where(ActionRow.incident_id == incident_id)
            if since is not None:
                q = q.where(ActionRow.t_updated >= since).order_by(ActionRow.t_updated, ActionRow.action_id)
            else:
                q = q.order_by(ActionRow.t_requested, ActionRow.seq)
            return [_to_record(r) for r in s.scalars(q.limit(limit)).all()]


__all__ = [
    "LEGAL_TRANSITIONS",
    "ActionNotFoundError",
    "ActionRow",
    "ActionStore",
    "AuditEntry",
    "AuditEvent",
    "DuplicateKeyError",
    "IllegalTransitionError",
    "KillSwitchRow",
    "KillSwitchState",
    "StateConflictError",
]
