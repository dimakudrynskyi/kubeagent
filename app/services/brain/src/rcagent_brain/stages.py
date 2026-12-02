"""Persistent incident stages of the brain (SQLite by default; any SQLAlchemy URL).

Two tables:

- `incident_stage` (`IncidentStage`): one row per run — `run_id` (PK), `stage`, `owner` (who drives
  the run: "http" = the brain service, "inprocess:<pid>" = a runner calling the orchestrator
  directly; each kind resumes only its own rows), the original
  `RemediateRequest` (`request_json`), the orchestrator's persisted run state (`payload_json`: the
  partial result plus what is needed to resume — brief, current "before" check, pending decision,
  in-flight action, counters), `created_at`, `updated_at`. The row is rewritten at every stage
  transition, BEFORE the side effect of the next stage starts (see `orchestrator`).
- `approval_verdict`: one row per (run_id, decision_seq), insert-only: the human verdict
  (`approved` / `rejected`) or the brain's own `expired`. Insert-only keeps the verdict out of the
  orchestrator's read-modify-write of `payload_json` (an approval arriving while the worker saves its
  state can never be overwritten) and makes the first verdict win: a later conflicting verdict sees
  the existing row.

All writes go through one process-level lock (`StageStore.lock`), which the approve/reject endpoint
also holds for its check-then-insert. One brain process per database (as for the actuator); the runner
uses its own database file in-process. File databases run in WAL mode with a 5 s busy timeout;
`sqlite:///:memory:` uses one shared connection (StaticPool).
Timestamps are stored as ISO-8601 strings with offset, so SQLite keeps the time zone.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    event,
    insert,
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.engine import Engine, RowMapping
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from rcagent_core.settings import Settings

Stage = Literal[
    "slo_before", "deciding", "policy", "awaiting_approval", "acting", "verifying", "rollback", "done"
]
STAGES: tuple[str, ...] = get_args(Stage)
VerdictKind = Literal["approved", "rejected", "expired"]

OWNER_HTTP = "http"
OWNER_INPROCESS = "inprocess"

metadata = MetaData()

incident_stage = Table(
    "incident_stage",
    metadata,
    Column("run_id", String(160), primary_key=True),
    Column("stage", String(32), nullable=False),
    Column("owner", String(64), nullable=False, server_default=OWNER_HTTP),
    Column("request_json", Text, nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("created_at", String(40), nullable=False),
    Column("updated_at", String(40), nullable=False),
)

approval_verdict = Table(
    "approval_verdict",
    metadata,
    Column("run_id", String(160), primary_key=True),
    Column("decision_seq", Integer, primary_key=True, autoincrement=False),
    Column("verdict", String(16), nullable=False),
    Column("decided_by", String(160), nullable=False),
    Column("reason", Text, nullable=False),
    Column("approval_id", String(64), nullable=True),
    Column("t", String(40), nullable=False),
)


def _utcnow() -> datetime:
    return datetime.now(UTC)


def owner_kind(owner: str) -> str:
    """ "http" or "inprocess" (the pid suffix of "inprocess:<pid>" dropped)."""
    return owner.split(":", 1)[0]


def default_db_path(settings: Settings | None = None) -> Path:
    """`<app>/.dev/brain.db`, absolute: `app/` is the parent of `CONFIGS_DIR` (default `configs`)."""
    s = settings or Settings()
    return s.configs_dir.resolve().parent / ".dev" / "brain.db"


def db_url(value: str | None, settings: Settings | None = None) -> str:
    """`BRAIN_DB`: a SQLAlchemy URL, or a file path for SQLite; None → `default_db_path()`. The
    parent directory of a SQLite file is created."""
    if value and "://" in value:
        if value.startswith("sqlite:///") and value != "sqlite:///:memory:":
            Path(value.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        return value
    path = Path(value) if value else default_db_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{path.resolve()}"


@dataclass(frozen=True)
class StoredRun:
    run_id: str
    stage: str
    owner: str
    request_json: str
    payload_json: str
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class Verdict:
    run_id: str
    decision_seq: int
    verdict: VerdictKind
    decided_by: str
    reason: str
    approval_id: str | None
    t: datetime


class DuplicateRunError(Exception):
    pass


def _sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.close()


def _run(row: RowMapping) -> StoredRun:
    return StoredRun(
        run_id=row["run_id"],
        stage=row["stage"],
        owner=row["owner"],
        request_json=row["request_json"],
        payload_json=row["payload_json"],
        created_at=datetime.fromisoformat(row["created_at"]),
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _verdict(row: RowMapping) -> Verdict:
    return Verdict(
        run_id=row["run_id"],
        decision_seq=int(row["decision_seq"]),
        verdict=row["verdict"],
        decided_by=row["decided_by"],
        reason=row["reason"],
        approval_id=row["approval_id"],
        t=datetime.fromisoformat(row["t"]),
    )


class StageStore:
    def __init__(self, url: str, clock: Callable[[], datetime] = _utcnow) -> None:
        sqlite = url.startswith("sqlite")
        connect_args = {"check_same_thread": False} if sqlite else {}
        if sqlite and ":memory:" in url:
            self.engine: Engine = create_engine(url, connect_args=connect_args, poolclass=StaticPool)
        else:
            self.engine = create_engine(url, connect_args=connect_args)
            if sqlite:
                event.listen(self.engine, "connect", _sqlite_pragmas)
        metadata.create_all(self.engine)
        columns = {c["name"] for c in inspect(self.engine).get_columns("incident_stage")}
        if "owner" not in columns:  # a database created before the owner column
            with self.engine.begin() as conn:
                ddl = (
                    f"ALTER TABLE incident_stage ADD COLUMN owner VARCHAR(64) NOT NULL DEFAULT '{OWNER_HTTP}'"
                )
                conn.execute(text(ddl))
        self._clock = clock
        self._lock = threading.RLock()

    @contextmanager
    def lock(self) -> Iterator[None]:
        """The write lock; held by callers that need check-then-write atomicity."""
        with self._lock:
            yield

    def ping(self) -> bool:
        try:
            with self.engine.connect() as conn:
                conn.execute(select(1))
            return True
        except Exception:
            return False

    # -- incident stages -------------------------------------------------------

    def create(
        self, run_id: str, stage: str, request_json: str, payload_json: str, *, owner: str = OWNER_HTTP
    ) -> StoredRun:
        now = self._clock().isoformat()
        with self._lock, self.engine.begin() as conn:
            try:
                conn.execute(
                    insert(incident_stage).values(
                        run_id=run_id,
                        stage=stage,
                        owner=owner,
                        request_json=request_json,
                        payload_json=payload_json,
                        created_at=now,
                        updated_at=now,
                    )
                )
            except IntegrityError as exc:
                raise DuplicateRunError(run_id) from exc
        stored = self.get(run_id)
        assert stored is not None  # noqa: S101 - just inserted
        return stored

    def save(self, run_id: str, stage: str, payload_json: str) -> None:
        with self._lock, self.engine.begin() as conn:
            result = conn.execute(
                update(incident_stage)
                .where(incident_stage.c.run_id == run_id)
                .values(stage=stage, payload_json=payload_json, updated_at=self._clock().isoformat())
            )
            if result.rowcount != 1:
                raise KeyError(f"run {run_id} not found")

    def get(self, run_id: str) -> StoredRun | None:
        with self.engine.connect() as conn:
            row = (
                conn.execute(select(incident_stage).where(incident_stage.c.run_id == run_id))
                .mappings()
                .first()
            )
        return _run(row) if row is not None else None

    def claim(self, run_id: str, owner: str) -> None:
        """Record `owner` as the driver of the run (a resume by another process of the same kind)."""
        with self._lock, self.engine.begin() as conn:
            conn.execute(update(incident_stage).where(incident_stage.c.run_id == run_id).values(owner=owner))

    def open_runs(self, kind: str | None = None) -> list[StoredRun]:
        """Runs whose stage is not `done`, oldest first; `kind` ("http" / "inprocess") filters by
        owner kind."""
        with self.engine.connect() as conn:
            rows = (
                conn.execute(
                    select(incident_stage)
                    .where(incident_stage.c.stage != "done")
                    .order_by(incident_stage.c.created_at)
                )
                .mappings()
                .all()
            )
        runs = [_run(r) for r in rows]
        return runs if kind is None else [r for r in runs if owner_kind(r.owner) == kind]

    # -- approval verdicts -----------------------------------------------------

    def get_verdict(self, run_id: str, decision_seq: int) -> Verdict | None:
        with self.engine.connect() as conn:
            row = (
                conn.execute(
                    select(approval_verdict).where(
                        approval_verdict.c.run_id == run_id, approval_verdict.c.decision_seq == decision_seq
                    )
                )
                .mappings()
                .first()
            )
        return _verdict(row) if row is not None else None

    def put_verdict(
        self,
        run_id: str,
        decision_seq: int,
        verdict: VerdictKind,
        *,
        decided_by: str,
        reason: str = "",
        approval_id: str | None = None,
    ) -> tuple[Verdict, bool]:
        """Insert the verdict unless one exists; returns (the stored verdict, created)."""
        with self._lock:
            existing = self.get_verdict(run_id, decision_seq)
            if existing is not None:
                return existing, False
            with self.engine.begin() as conn:
                conn.execute(
                    insert(approval_verdict).values(
                        run_id=run_id,
                        decision_seq=decision_seq,
                        verdict=verdict,
                        decided_by=decided_by,
                        reason=reason,
                        approval_id=approval_id,
                        t=self._clock().isoformat(),
                    )
                )
            stored = self.get_verdict(run_id, decision_seq)
            assert stored is not None  # noqa: S101 - just inserted
            return stored, True
