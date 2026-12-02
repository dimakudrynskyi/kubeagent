"""Persisted state of active faults so `runner cleanup` and crash recovery can undo them.

One JSON file per active fault under <results>/raw/.active/<run_id>.json (never part of results).
The end of the last cleanup (and whether the stand was healthy then) is kept next to them in
`<results>/raw/.active/last-cleanup.state` (not `*.json`, so it is never read as a fault), so the
clean gap before the next injection survives process boundaries (separate `runner run`
invocations, runner API restarts, remote matrix resumes).

An entry is saved with `phase="injecting"` BEFORE `fault.inject()` is called and updated to
`phase="injected"` (with the chaos object / previous env) right after it returns, so a crash in the
middle of an injection still leaves the run on record; `runner cleanup` handles both phases (it
deletes the run's chaos objects by label and, for bad_deploy, restores the env when it is known).

`runner.lock` (same directory, not `*.json`) is the local single-runner lock (`RunnerLock`): a
`runner matrix` / `runner run` holds an exclusive `flock` on it for its lifetime, so two runners can
never act on one stand from the same host; `remote-runner.sh start` refuses while it is held. The
cluster-scoped run lease (`lease.py`) covers runners on different hosts.
"""

from __future__ import annotations

import fcntl
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel

from rcagent_core.schemas import Scenario
from rcagent_core.store import fsync_dir


class ActiveFault(BaseModel):
    run_id: str
    scenario: Scenario
    t_inject: datetime
    chaos_kind: str | None = None
    chaos_name: str | None = None
    previous_env: dict[str, str | None] = {}
    revision_before: int | None = None
    extra: dict[str, Any] = {}
    # Actuator action ids the cleanup could not undo (stand not restored): the preflight refuses new
    # incidents while any exist; `runner cleanup` / `POST /cleanup` retry them.
    leftover_actions: list[str] = []
    # "injecting": saved before fault.inject() (the chaos object / env may or may not exist yet);
    # "injected": updated after it returned. Entries written before this field = "injected".
    phase: Literal["injecting", "injected"] = "injected"


class LastCleanup(BaseModel):
    t_end: AwareDatetime
    healthy: bool
    run_id: str | None = None


LAST_CLEANUP_FILE = "last-cleanup.state"
LOCK_FILE = "runner.lock"


def _atomic_write(path: Path, payload: str) -> None:
    # ".state" suffix: a crash leaves at most a stray temp file that `all()` never reads as a fault
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".state")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise
    fsync_dir(path.parent)


class RunnerLockedError(RuntimeError):
    """Another runner process on this host holds `runner.lock`."""


class RunnerLock:
    """Exclusive, non-blocking `flock` on `<results>/raw/.active/runner.lock` for the process
    lifetime (released by the kernel when the process exits, also on a crash). The file holds the
    holder's pid and command for `remote-runner.sh status`."""

    def __init__(self, results_dir: Path) -> None:
        self.path = Path(results_dir) / "raw" / ".active" / LOCK_FILE
        self._fd: int | None = None

    def acquire(self, what: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            holder = os.pread(fd, 512, 0).decode(errors="replace").strip()
            os.close(fd)
            raise RunnerLockedError(
                f"another runner holds {self.path} ({holder or 'unknown holder'}): one runner per stand"
            ) from None
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"pid={os.getpid()} {what}\n".encode(), 0)
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            fcntl.flock(self._fd, fcntl.LOCK_UN)
            os.close(self._fd)
            self._fd = None


class ActiveFaultStore:
    def __init__(self, results_dir: Path) -> None:
        self.dir = Path(results_dir) / "raw" / ".active"

    def save(self, state: ActiveFault) -> Path:
        """Atomic, durable replace (temp file + fsync + `os.replace` + directory fsync)."""
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"{state.run_id}.json"
        _atomic_write(path, state.model_dump_json(indent=2))
        return path

    def remove(self, run_id: str) -> None:
        (self.dir / f"{run_id}.json").unlink(missing_ok=True)

    def all(self) -> list[ActiveFault]:
        if not self.dir.exists():
            return []
        return [ActiveFault.model_validate_json(p.read_text()) for p in sorted(self.dir.glob("*.json"))]

    def save_last_cleanup(self, t_end: datetime, healthy: bool, run_id: str | None = None) -> None:
        """Persist the end of a cleanup (atomic replace; a later end never goes backwards)."""
        prev = self.last_cleanup()
        if prev is not None and prev.t_end > t_end:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        payload = LastCleanup(t_end=t_end, healthy=healthy, run_id=run_id).model_dump_json()
        _atomic_write(self.dir / LAST_CLEANUP_FILE, payload)

    def last_cleanup(self) -> LastCleanup | None:
        path = self.dir / LAST_CLEANUP_FILE
        if not path.exists():
            return None
        try:
            return LastCleanup.model_validate_json(path.read_text())
        except ValueError:
            return None
