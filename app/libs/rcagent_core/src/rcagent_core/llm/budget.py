"""Persistent API spend ledger enforcing the per-incident and per-day caps (ADR-003).

One JSON file per UTC day: `{date, total_usd, total_micro_usd, charges: [{t, incident_id, usd,
micro_usd}]}`. Amounts are kept as integer micro-USD (the `*_usd` floats are for humans) so a total
exactly at a cap compares correctly. Day files are never deleted. Every operation is
load-modify-write under an exclusive `fcntl.flock` on `<root>/.lock`, so several runner processes
may share one ledger without losing charges; writes are atomic (fsynced temp file + `os.replace`).
The clock is read once per operation, so a charge never straddles midnight between the file it
picks and the timestamp it records.

Intended call pattern for one LLM call:
1. `allow(incident_id, estimate)` before the call (single runner), or `reserve(incident_id,
   estimate)` when several runners may spend concurrently (check + record are atomic);
2. `charge(incident_id, actual)` after the call with the actual cost. After a `reserve`, charge
   only the difference `actual - estimate` (it may be negative) to settle the reservation.

`allow` and `reserve` return a `BudgetVerdict`, truthy when the estimate fits; a refusal names the
cap that refused it: "total" when the spend over all day files of the ledger would exceed the
optional total cap, else "daily" when the day's total would exceed the daily cap - both checked
first, since they halt the experiment matrix - else "incident". The caller tells them apart: the
per-incident cap is a limit of the method (the incident ends, the matrix continues), the daily and
total caps stop the matrix (ADR-022).
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from rcagent_core.llm.base import Caps, load_llms
from rcagent_core.settings import Settings

MICRO = 1_000_000


def default_budget_root() -> Path:
    """`<results_dir>/raw/.budget/`."""
    return Settings().results_dir / "raw" / ".budget"


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _micro(usd: float) -> int:
    return round(usd * MICRO)


@dataclass(frozen=True)
class BudgetVerdict:
    """The answer of `allow` / `reserve`: truthy when the estimate fits; else `cap` names the cap."""

    ok: bool
    cap: Literal["incident", "daily", "total"] | None = None

    def __bool__(self) -> bool:
        return self.ok


_FITS = BudgetVerdict(ok=True)


class Budget:
    def __init__(
        self,
        root: Path | None = None,
        caps: Caps | None = None,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.root = root if root is not None else default_budget_root()
        self.caps = caps if caps is not None else load_llms().caps
        self._clock = clock

    @contextmanager
    def _locked(self) -> Iterator[tuple[datetime, dict[str, Any]]]:
        """Lock the ledger, yield (now, today's data). The caller mutates `data` in place; it is
        written back (atomically) only if it changed. `data["_earlier_micro"]` (not written) is the
        spend of all other day files, read under the same lock."""
        now = self._clock().astimezone(UTC)
        day = f"{now:%Y-%m-%d}"
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / f"{day}.json"
        with (self.root / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                data: dict[str, Any]
                if path.exists():
                    data = json.loads(path.read_text())
                else:
                    data = {"date": day, "total_usd": 0.0, "total_micro_usd": 0, "charges": []}
                earlier = sum(
                    int(json.loads(other.read_text())["total_micro_usd"])
                    for other in self.root.glob("????-??-??.json")
                    if other.name != path.name
                )
                before = data["total_micro_usd"], len(data["charges"])
                data["_earlier_micro"] = earlier
                yield now, data
                del data["_earlier_micro"]
                if (data["total_micro_usd"], len(data["charges"])) != before:
                    self._write(path, data)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _write(self, path: Path, data: dict[str, Any]) -> None:
        with tempfile.NamedTemporaryFile(
            "w", dir=self.root, prefix=f"{path.name}.", suffix=".tmp", delete=False
        ) as tmp:
            try:
                json.dump(data, tmp, indent=2)
                tmp.flush()
                os.fsync(tmp.fileno())
            except BaseException:
                Path(tmp.name).unlink(missing_ok=True)
                raise
        os.replace(tmp.name, path)

    @staticmethod
    def _incident_micro(data: dict[str, Any], incident_id: str) -> int:
        return int(sum(c["micro_usd"] for c in data["charges"] if c["incident_id"] == incident_id))

    @staticmethod
    def _record(data: dict[str, Any], now: datetime, incident_id: str, micro: int) -> None:
        data["charges"].append(
            {
                "t": now.isoformat(),
                "incident_id": incident_id,
                "usd": micro / MICRO,
                "micro_usd": micro,
            }
        )
        data["total_micro_usd"] += micro
        data["total_usd"] = data["total_micro_usd"] / MICRO

    def _fits(self, data: dict[str, Any], incident_id: str, micro: int) -> BudgetVerdict:
        total = self.caps.total_usd
        if total is not None and data["_earlier_micro"] + data["total_micro_usd"] + micro > _micro(total):
            return BudgetVerdict(ok=False, cap="total")
        if data["total_micro_usd"] + micro > _micro(self.caps.daily_usd):
            return BudgetVerdict(ok=False, cap="daily")
        if self._incident_micro(data, incident_id) + micro > _micro(self.caps.incident_usd):
            return BudgetVerdict(ok=False, cap="incident")
        return _FITS

    def spent_today(self) -> float:
        with self._locked() as (_, data):
            return float(data["total_micro_usd"]) / MICRO

    def spent_total(self) -> float:
        """Spend over all day files of the ledger."""
        with self._locked() as (_, data):
            return float(data["_earlier_micro"] + data["total_micro_usd"]) / MICRO

    def spent_incident(self, incident_id: str) -> float:
        """Spend of the incident within the current UTC day (an incident is a single run)."""
        with self._locked() as (_, data):
            return self._incident_micro(data, incident_id) / MICRO

    def charge(self, incident_id: str, usd: float) -> None:
        """Record spend unconditionally (the call has already happened). May be negative to settle
        a `reserve` whose estimate exceeded the actual cost."""
        with self._locked() as (now, data):
            self._record(data, now, incident_id, _micro(usd))

    def allow(self, incident_id: str, estimated_usd: float) -> BudgetVerdict:
        """Falsy when the estimate would push today's total or the incident's total over a cap
        (a total exactly at the cap is allowed). Read-only; not atomic with a later `charge`."""
        with self._locked() as (_, data):
            return self._fits(data, incident_id, _micro(estimated_usd))

    def reserve(self, incident_id: str, estimated_usd: float) -> BudgetVerdict:
        """Atomic `allow` + `charge(estimate)`: records the estimate and returns a truthy verdict
        if it fits, otherwise records nothing and returns the refusing cap."""
        with self._locked() as (now, data):
            micro = _micro(estimated_usd)
            verdict = self._fits(data, incident_id, micro)
            if verdict:
                self._record(data, now, incident_id, micro)
            return verdict
