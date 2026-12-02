"""Append-only store of run records: results/raw/<experiment_id>/<run_id>.json.

Raw records are never overwritten (CLAUDE.md: "сирі дані не перезаписуються").
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from rcagent_core.schemas import Configuration, IncidentRecord


def fsync_dir(directory: Path) -> None:
    """fsync a directory so a rename into it is durable (no-op where directories cannot be opened)."""
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class RunStore:
    def __init__(self, results_dir: Path) -> None:
        self.raw_dir = Path(results_dir) / "raw"

    @staticmethod
    def new_run_id(now: datetime, scenario_id: str, configuration: Configuration, seq: int) -> str:
        return f"{now:%Y%m%dT%H%M%SZ}-{scenario_id}-{configuration}-{seq:02d}"

    def path_for(self, experiment_id: str, run_id: str) -> Path:
        return self.raw_dir / experiment_id / f"{run_id}.json"

    def exists(self, experiment_id: str, run_id: str) -> bool:
        return self.path_for(experiment_id, run_id).exists()

    def write(self, record: IncidentRecord) -> Path:
        """Atomically and durably write a new record (temp file fsynced, `os.replace`, directory
        fsynced); refuse to overwrite an existing one."""
        path = self.path_for(record.experiment_id, record.run_id)
        if path.exists():
            raise FileExistsError(f"run record already exists: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = record.model_dump_json(indent=2)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())  # the data is on disk before the name points at it
            os.replace(tmp, path)
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            raise
        fsync_dir(path.parent)  # the rename itself survives a crash / power loss
        return path

    def read(self, path: Path) -> IncidentRecord:
        return IncidentRecord.model_validate_json(path.read_text(encoding="utf-8"))

    def iter_records(self, experiment_id: str) -> Iterator[IncidentRecord]:
        folder = self.raw_dir / experiment_id
        if not folder.exists():
            return
        for path in sorted(folder.glob("*.json")):
            yield self.read(path)

    def run_ids(self, experiment_id: str) -> set[str]:
        folder = self.raw_dir / experiment_id
        return {p.stem for p in folder.glob("*.json")} if folder.exists() else set()
