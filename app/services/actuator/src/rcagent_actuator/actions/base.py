"""Action protocol: every action of the fixed vocabulary records its "before" state, executes, and
(except restart_pod) has a deterministic undo computed from "before" alone.

Contract used by the service and by crash recovery:

- `record_before` only reads the cluster; it runs before any write and its result is persisted
  before the state `executing` is entered.
- `validate` checks the preconditions against (target, params, before) without writing; it runs
  after "before" is recorded and before the dry-run branch, so an invalid action fails the same way
  in both modes. `ActionError` always means "no write happened".
- `execute` performs the writes. `stop()` (if given) is polled between steps of multi-step actions
  (restart_pod between pods); a non-None reason aborts with `ActionInterruptedError` carrying the
  partial "after".
- `undo_spec(before)` is the persisted description of the undo (None = no undo: restart_pod).
- `undo` depends only on `before` (and `after`, if any); every undo is idempotent, so running it
  twice (e.g. a crash during a rollback followed by a repeated rollback request) is safe.
- `matches_before(target, before)`: the cluster is (back) in the recorded "before" state — the
  `restored` verdict after an undo.
- `untouched(target, before)`: stronger than `matches_before` where the observable state can lag the
  stored one: the undo may be skipped entirely. Default = `matches_before`; traffic_limit also
  requires that the proxy was not restarted since "before" (a restored ConfigMap is not yet in effect
  until the proxy restarts).
- `matches_after(target, params, before)`: the cluster is in the state `execute` targets, i.e. the
  action's write was committed. It is derived from (params, before), not from the `after` returned by
  `execute`, because a crash between the write and persisting `after` leaves no `after` to compare to.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from rcagent_actuator.k8s import Writer
from rcagent_core.policy import PolicyConfig
from rcagent_core.schemas import ActionName


class ActionError(RuntimeError):
    """The action cannot be carried out (precondition failed); raised before any cluster write."""


class ActionInterruptedError(RuntimeError):
    """A multi-step action was stopped part-way (kill switch); some writes already happened."""

    def __init__(self, message: str, after: dict[str, Any]) -> None:
        super().__init__(message)
        self.after = after


# Polled between steps of a multi-step action: a reason (str) to stop, or None to continue.
StopCheck = Callable[[], str | None]


class Action(Protocol):
    name: ActionName

    def record_before(self, target: str, params: dict[str, Any]) -> dict[str, Any]: ...

    def validate(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> None: ...

    def execute(
        self, target: str, params: dict[str, Any], before: dict[str, Any], stop: StopCheck | None = None
    ) -> dict[str, Any]: ...

    def undo_spec(self, before: dict[str, Any]) -> dict[str, Any] | None: ...

    def undo(self, target: str, before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]: ...

    def matches_before(self, target: str, before: dict[str, Any]) -> bool: ...

    def untouched(self, target: str, before: dict[str, Any]) -> bool: ...

    def matches_after(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> bool: ...


class ActionFactory(Protocol):
    def __call__(self, writer: Writer, policy: PolicyConfig) -> Action: ...


class BaseAction:
    """Shared plumbing: the writer, the policy parameters and the undo operator name from
    `PolicyConfig.undo` (P3), so the persisted undo spec names the same operator as the policy."""

    name: ActionName

    def __init__(self, writer: Writer, policy: PolicyConfig) -> None:
        self.writer = writer
        self.policy = policy

    @property
    def undo_operator(self) -> str:
        return self.policy.undo.get(self.name, "none")

    def validate(self, target: str, params: dict[str, Any], before: dict[str, Any]) -> None:
        """No preconditions beyond a recordable "before" (overridden where there are)."""

    def matches_before(self, target: str, before: dict[str, Any]) -> bool:
        raise NotImplementedError

    def untouched(self, target: str, before: dict[str, Any]) -> bool:
        """The undo can be skipped: by default exactly when the cluster matches "before"."""
        return self.matches_before(target, before)


def int_param(params: dict[str, Any], key: str, default: int) -> int:
    """An integer parameter of the request; rejects bools, non-integers and non-positive values."""
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ActionError(f"parameter {key!r} must be a positive integer, got {value!r}")
    return value
