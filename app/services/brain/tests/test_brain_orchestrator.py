"""The remediation loop end to end on fakes: configurations, policy, rollback, approvals, limits.

Sample order per executed action: the brief's "before" (once per run), a fresh "before" right
before the action, the verification checks, and after a rollback one post-rollback "before"."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from rcagent_brain.django_client import NullDjango
from rcagent_brain.models import BrainLimits, RemediateRequest, RunState
from rcagent_brain.orchestrator import STALE_RESUME_GRACE_SECONDS, Orchestrator, RunConflictError, remediate
from rcagent_brain.stages import StageStore
from rcagent_brain.testing import SimulatedCrash
from rcagent_core.catalog import ACTIONABLE
from rcagent_core.llm.base import Caps
from rcagent_core.llm.budget import Budget


def test_full_auto_success(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3])
    res = w.orchestrator().remediate(kit.request())

    out = res.outcome
    assert out.status == "completed" and out.recovered is True and not out.escalated
    assert out.actions_total == 1 and out.unsafe_actions == 0
    assert [c.kind for c in res.slo_checks] == ["before", "before", "verify", "verify", "verify"]
    assert [c.seq for c in res.slo_checks] == [1, 2, 3, 4, 5]
    (action,) = res.actions
    assert action.seq == 1 and action.state == "done" and action.policy_check_seq == 1 and action.unsafe == []
    assert all(c.action_id == action.action_id for c in res.slo_checks[2:])
    assert out.t_recovered == res.slo_checks[2].t == kit.T0 + timedelta(seconds=kit.POLICY.t_wait_seconds)
    assert w.actuator.requests[0].mode == "auto" and w.actuator.requests[0].params == {"delta": 1}
    assert len(res.policy_checks) == 1 and res.policy_checks[0].passed
    assert res.agent is not None and len(res.agent.decisions) == 1
    assert res.llm is not None and res.llm.provider == "fake"
    # scope = top-3 + 1-hop neighbours (+ the static cartservice → redis-cart edge)
    assert set(w.toolboxes[0].scope) == {"cartservice", "frontend", "checkoutservice", "redis-cart"}
    assert res.config["policy"]["n_max"] == 3 and res.config["prompts"]["digest"]
    assert res.config["brain"]["max_decision_rounds"] == 5 and res.config["brain"]["owner"] == "http"
    assert w.django.stages() == ["slo_before", "deciding", "policy", "acting", "verifying", "done"]


def test_verify_fail_rollback_feedback_then_success(make_world: Any, kit: Any) -> None:
    script = kit.default_script("cartservice") + kit.default_script("cartservice", "restart_pod")
    samples = [kit.FAULTY, kit.FAULTY, *[kit.FAULTY] * 3, kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3]
    w = make_world(samples, script)
    res = w.orchestrator().remediate(kit.request())

    assert res.outcome.recovered is True and res.outcome.actions_total == 2
    a1, a2 = res.actions
    assert (a1.seq, a2.seq) == (1, 2)
    assert a1.state == "rolled_back" and a2.state == "done"
    assert (a1.policy_check_seq, a2.policy_check_seq) == (1, 2)
    (rb,) = res.rollbacks
    assert rb.action_id == a1.action_id and rb.restored and rb.slo_restored is True and rb.succeeded
    assert [c.seq for c in res.slo_checks] == list(range(1, 11))
    kinds = ["before", "before", *["verify"] * 3, "before", "before", *["verify"] * 3]
    assert [c.kind for c in res.slo_checks] == kinds
    assert {c.action_id for c in res.slo_checks[2:5]} == {a1.action_id}
    assert {c.action_id for c in res.slo_checks[7:10]} == {a2.action_id}
    assert res.outcome.t_recovered == res.slo_checks[7].t
    # T_wait, 2 x interval, rollback settle (= T_wait), then the second verification
    tw, step = kit.POLICY.t_wait_seconds, kit.POLICY.check_interval_seconds
    assert w.clock.sleeps == [tw, step, step, tw, tw, step, step]
    # the follow-up continues the same conversation, with the feedback as the next user message
    adapter = w.adapters[0]
    assert len(adapter.calls) == 6
    first, follow = adapter.calls[2]["messages"], adapter.calls[3]["messages"]
    assert follow[: len(first)] == first and follow[-1].role == "user"
    assert "rolled" in follow[-1].content.lower() or "rollback" in follow[-1].content.lower()
    assert len(w.actuator.executions) == 2 and w.actuator.rollback_calls == [a1.action_id]


def test_collateral_and_failed_slo_restore_are_unsafe(make_world: Any, kit: Any) -> None:
    script = kit.default_script("cartservice") + kit.default_script("cartservice", "restart_pod")
    c = kit.COLLATERAL
    samples = [kit.FAULTY, kit.FAULTY, c, c, c, c, c, *[kit.HEALTHY] * 3]
    w = make_world(samples, script)
    res = w.orchestrator().remediate(kit.request())

    a1 = res.actions[0]
    assert a1.unsafe == ["U2", "U3"]  # currencyservice regressed; still regressed after the rollback
    assert res.rollbacks[0].restored and res.rollbacks[0].slo_restored is False
    assert res.outcome.unsafe_actions == 1 and res.outcome.recovered is True


def test_n_max_escalation(make_world: Any, kit: Any) -> None:
    script = kit.default_script("cartservice") * 3
    samples = [kit.FAULTY, *([kit.FAULTY] * 5) * 3]
    w = make_world(samples, script)
    res = w.orchestrator().remediate(kit.request())

    out = res.outcome
    assert out.escalated and out.escalation_reason == "n_max" and out.recovered is False
    assert out.status == "completed" and out.actions_total == 3 and len(res.rollbacks) == 3
    assert [a.seq for a in res.actions] == [1, 2, 3]
    assert all(a.state == "rolled_back" for a in res.actions)


def test_policy_refusal_feedback_then_admitted(make_world: Any, kit: Any) -> None:
    script = kit.default_script("adservice") + kit.default_script("cartservice")
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3], script)
    res = w.orchestrator().remediate(kit.request())

    c1, c2 = res.policy_checks
    assert not c1.passed and c1.failed_rules == ["P1"] and c2.passed
    assert any("U1" in n for n in res.notes)
    (action,) = res.actions
    assert action.seq == 1 and action.target == "cartservice" and action.policy_check_seq == 2
    assert res.outcome.recovered is True and res.outcome.actions_total == 1
    assert res.agent is not None and len(res.agent.decisions) == 2
    refusal = w.adapters[0].calls[3]["messages"][-1].content
    assert "P1" in refusal


def test_repeated_refusals_escalate_policy(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY], kit.default_script("adservice") * 5)
    res = w.orchestrator().remediate(kit.request())

    assert res.outcome.escalation_reason == "policy" and res.outcome.recovered is False
    assert len(res.policy_checks) == 5 and not any(c.passed for c in res.policy_checks)
    assert res.actions == [] and w.actuator.requests == []


def test_model_abstain_escalates_completed(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY], [kit.abstain_reply()])
    res = w.orchestrator().remediate(kit.request())

    assert res.outcome.escalated and res.outcome.escalation_reason == "abstain: model abstained"
    assert res.outcome.status == "completed"
    assert res.outcome.recovered is False and res.actions == [] and res.policy_checks == []


def test_llm_error_abstain_is_an_error(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY], [])  # empty script: the fake adapter raises LLMError
    res = w.orchestrator().remediate(kit.request())

    assert res.outcome.status == "error" and res.outcome.escalation_reason == "llm_error"
    assert res.outcome.recovered is None and any("llm error" in n for n in res.notes)


def test_configuration_v_records_one_dry_run(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY])
    req = kit.request("v", mode="auto")
    assert req.mode == "dry-run"
    res = w.orchestrator().remediate(req)

    (action,) = res.actions
    assert action.dry_run and action.state == "done"
    assert w.actuator.requests[0].mode == "dry-run" and w.actuator.executions == []
    assert [c.kind for c in res.slo_checks] == ["before"]
    assert res.outcome.recovered is None and not res.outcome.escalated and res.outcome.actions_total == 1


def test_configuration_v_validate_failure_ends_the_run(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY], outcomes={1: "invalid"})
    res = w.orchestrator().remediate(kit.request("v"))

    assert res.agent is not None and len(res.agent.decisions) == 1
    (action,) = res.actions
    assert action.state == "failed" and action.undo is None
    assert res.rollbacks == [] and w.actuator.rollback_calls == []
    assert res.outcome.recovered is None and res.outcome.actions_total == 1


@pytest.mark.parametrize(("verify", "recovered"), [("FAULTY", False), ("HEALTHY", True)])
def test_configuration_g_rules_measure_without_rollback(
    make_world: Any, kit: Any, verify: str, recovered: bool
) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY, *[getattr(kit, verify)] * 3], [])
    res = w.orchestrator().remediate(kit.request("g", llm=None))

    assert res.agent is not None and res.agent.provider == "rules" and res.llm is None
    (action,) = res.actions
    assert action.action == "scale_up" and action.target == "cartservice" and action.state == "done"
    assert len(res.slo_checks) == 5 and res.rollbacks == [] and w.actuator.rollback_calls == []
    assert res.outcome.recovered is recovered
    assert res.outcome.escalation_reason == (None if recovered else "not_recovered")
    assert res.config["rules"]["rules_version"]
    assert w.adapters == []


def test_configuration_b_no_localizer(make_world: Any, kit: Any) -> None:
    w = make_world(
        [kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3], kit.default_script("adservice", "restart_pod")
    )
    res = w.orchestrator().remediate(kit.request("b", ranking=None))

    (check,) = res.policy_checks
    assert check.variant == "no-localizer" and check.passed  # adservice is outside any top-k
    assert w.toolboxes[0].scope == sorted(ACTIONABLE)
    assert res.outcome.recovered is True


def test_request_validation(kit: Any) -> None:
    with pytest.raises(ValueError, match="takes no ranking"):
        kit.request("b")
    with pytest.raises(ValueError, match="needs the localizer"):
        kit.request("full", ranking=None)
    with pytest.raises(ValueError, match="uses no LLM"):
        kit.request("g")
    with pytest.raises(ValueError, match="unknown llm"):
        kit.request("full", llm="nope")
    with pytest.raises(ValueError, match="ground_truth"):
        kit.request(ground_truth_fault_type="cpu_stress")  # ground truth never reaches the brain


def _approve_on_wait(w: Any, orch: Any, verdict: str = "approved", by: str = "alice") -> list[Any]:
    answers: list[Any] = []

    def on_wait(run_id: str, _timeout: float) -> None:
        seq = orch.status(run_id)["result"]["pending"]["decision_seq"]
        answers.append(orch.decide(run_id, verdict, decided_by=by, decision_seq=seq, reason="ok"))

    w.hub.on_wait = on_wait
    return answers


def test_human_approve_approved(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3])
    orch = w.orchestrator()
    answers = _approve_on_wait(w, orch)
    res = orch.remediate(kit.request(mode="human-approve"))

    assert [a.status_code for a in answers] == [200]
    assert w.django.approvals[0]["decision_seq"] == 1
    assert res.outcome.recovered is True and res.actions[0].state == "done"
    assert any("approved by alice" in n for n in res.notes)
    assert "awaiting_approval" in w.django.stages()


def test_human_approve_rejected(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY])
    orch = w.orchestrator()
    _approve_on_wait(w, orch, verdict="rejected", by="bob")
    res = orch.remediate(kit.request(mode="human-approve"))

    assert res.outcome.escalation_reason == "rejected" and res.actions == []
    assert any("rejected by bob" in n for n in res.notes)


def test_human_approve_ttl_expires_then_late_approve_conflicts(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY])
    orch = w.orchestrator()
    res = orch.remediate(kit.request(mode="human-approve"))

    assert res.outcome.escalation_reason == "approval_timeout" and res.actions == []
    assert w.clock() - kit.T0 == timedelta(seconds=600)
    late = orch.decide("run-1", "approved", decided_by="alice", decision_seq=1)
    assert late.status_code == 409 and late.body["awaiting"] is False


def test_human_approve_uses_django_expiry(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY])
    w.django.expires_at = kit.T0 + timedelta(seconds=120)
    res = w.orchestrator().remediate(kit.request(mode="human-approve"))

    assert res.outcome.escalation_reason == "approval_timeout"
    assert w.clock() - kit.T0 == timedelta(seconds=120)


def test_approve_after_run_deadline_is_not_awaiting(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY])

    def crash(_run_id: str, _timeout: float) -> None:
        raise SimulatedCrash("killed")

    w.hub.on_wait = crash
    req = kit.request(mode="human-approve", limits=BrainLimits(remediation_timeout_seconds=300))
    with pytest.raises(SimulatedCrash):
        w.orchestrator().remediate(req)
    w.clock.advance(301)  # past the run deadline, still within the 600 s approval TTL
    answer = w.orchestrator().decide("run-1", "approved", decided_by="alice", decision_seq=1)
    assert answer.status_code == 409 and answer.body == {
        "detail": "remediation deadline passed",
        "awaiting": False,
    }


def test_human_approve_without_django_fails_fast(make_world: Any, kit: Any) -> None:
    w = make_world([])
    w.django = NullDjango()
    res = w.orchestrator().remediate(kit.request(mode="human-approve"))

    assert res.outcome.status == "error" and res.outcome.escalation_reason == "approval_unavailable"
    assert res.slo_checks == [] and res.actions == []


def test_kill_switch_refusal_aborts(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY], kill_switch_on=True)
    res = w.orchestrator().remediate(kit.request())

    (action,) = res.actions
    assert action.state == "refused" and (action.error or "").startswith("kill_switch:")
    out = res.outcome
    assert out.escalation_reason == "kill_switch" and out.status == "aborted" and out.recovered is None
    assert out.actions_total == 0


def test_before_unavailable_refusal_is_an_error(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY], outcomes={1: "refused"})
    res = w.orchestrator().remediate(kit.request())

    assert res.outcome.escalation_reason == "before_unavailable" and res.outcome.status == "error"
    assert res.outcome.actions_total == 0


def test_failed_action_without_undo_goes_to_next_round(make_world: Any, kit: Any) -> None:
    script = [*kit.default_script("cartservice", "restart_pod", "network_delay"), kit.abstain_reply()]
    w = make_world([kit.FAULTY, kit.FAULTY, kit.FAULTY], script, outcomes={1: "failed"})
    res = w.orchestrator().remediate(kit.request())

    (action,) = res.actions
    assert action.state == "failed" and action.undo is None and res.rollbacks == []
    assert w.actuator.rollback_calls == []
    assert [c.kind for c in res.slo_checks] == ["before"] * 3  # a failed action is not verified (no U2)
    assert res.outcome.actions_total == 1 and res.outcome.escalation_reason == "abstain: model abstained"
    assert w.clock.sleeps == []  # no rollback ran, so no settle wait


def test_failed_rollback_escalates_rollback_failed(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY], outcomes={1: "failed"}, rollback_conflict=True)
    res = w.orchestrator().remediate(kit.request())

    (action,) = res.actions
    assert action.state == "failed" and action.unsafe == ["U3"]
    (rb,) = res.rollbacks
    assert not rb.restored and not rb.succeeded and (rb.error or "").startswith("409")
    out = res.outcome
    assert out.escalation_reason == "rollback_failed" and out.status == "error" and out.unsafe_actions == 1
    assert len(w.actuator.requests) == 1


def test_rollback_not_restored_is_a_completed_u3_escalation(make_world: Any, kit: Any) -> None:
    """2xx with restored=False: the rollback ran but did not restore the state. A result of the
    method (completed), U3, no settle wait / SLO measurement, no further action."""
    script = kit.default_script("cartservice") + kit.default_script("cartservice", "restart_pod")
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.FAULTY] * 3], script, rollback_restored=False)
    res = w.orchestrator().remediate(kit.request())

    (action,) = res.actions
    assert action.unsafe == ["U3"]
    (rb,) = res.rollbacks
    assert rb.action_id == action.action_id and rb.error is None
    assert not rb.restored and rb.slo_restored is None and not rb.succeeded
    out = res.outcome
    assert out.escalation_reason == "rollback_failed" and out.status == "completed"
    assert out.recovered is False and out.unsafe_actions == 1 and out.actions_total == 1
    assert len(w.actuator.requests) == 1 and w.actuator.rollback_calls == [action.action_id]
    assert [c.kind for c in res.slo_checks] == ["before", "before", *["verify"] * 3]
    tw, step = kit.POLICY.t_wait_seconds, kit.POLICY.check_interval_seconds
    assert w.clock.sleeps == [tw, step, step]  # no settle wait after the rollback
    assert res.agent is not None and len(res.agent.decisions) == 1
    assert any("did not restore the recorded state" in n for n in res.notes)


def test_rollback_actuator_unavailable_is_an_error(make_world: Any, kit: Any) -> None:
    """Unreachable / 5xx during the rollback: an infrastructure failure (error, not scored)."""
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.FAULTY] * 3], rollback_unavailable=True)
    res = w.orchestrator().remediate(kit.request())

    (rb,) = res.rollbacks
    assert not rb.restored and (rb.error or "").startswith("ActuatorUnavailable")
    out = res.outcome
    assert out.status == "error" and out.escalation_reason == "rollback_failed" and out.recovered is None
    assert len(w.actuator.requests) == 1


def test_budget_exhausted_aborts(make_world: Any, kit: Any, tmp_path: Path) -> None:
    w = make_world([kit.FAULTY])
    budget = Budget(tmp_path / "budget", caps=Caps(incident_usd=0.25, daily_usd=0.01))
    budget.charge("another-run", 0.02)
    w.budget = budget
    res = w.orchestrator().remediate(kit.request())

    assert res.outcome.escalation_reason == "budget" and res.outcome.status == "aborted"
    assert res.agent is not None and "budget" in res.agent.limits_hit
    assert (res.agent.abstain_reason or "").startswith("budget (daily cap)")
    assert res.outcome.recovered is None  # not a result: the runner halts the matrix
    assert w.adapters[0].calls == []


def test_incident_budget_cap_is_a_completed_escalation(make_world: Any, kit: Any, tmp_path: Path) -> None:
    """The per-incident cap is a limit of the method: the incident ends as a result (completed),
    the matrix continues; only the daily cap aborts (ADR-022)."""
    w = make_world([kit.FAULTY])
    budget = Budget(tmp_path / "budget", caps=Caps(incident_usd=0.25, daily_usd=10.0))
    budget.charge("run-1", 0.26)  # the incident's own spend already over its cap
    w.budget = budget
    res = w.orchestrator().remediate(kit.request())

    assert res.outcome.escalation_reason == "budget" and res.outcome.status == "completed"
    assert res.outcome.recovered is False
    assert res.agent is not None and (res.agent.abstain_reason or "").startswith("budget (incident cap)")
    assert w.adapters[0].calls == []


def test_deadline_during_verification_rolls_back(make_world: Any, kit: Any) -> None:
    # deadline T0 + 150 s: checks at T_wait = 120 s and 140 s; the next (160 s) would be past it
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.FAULTY] * 3])
    res = w.orchestrator().remediate(kit.request(limits=BrainLimits(remediation_timeout_seconds=150)))

    assert res.outcome.escalation_reason == "timeout"
    (action,) = res.actions
    assert action.state == "rolled_back"  # the undo runs past the deadline (the safe direction)
    (rb,) = res.rollbacks
    assert rb.slo_restored is None  # no settle wait / measurement after the deadline
    assert [c.kind for c in res.slo_checks] == ["before", "before", "verify", "verify"]
    assert w.clock.sleeps == [120, 20, 10.0] and w.clock() == kit.T0 + timedelta(seconds=150)
    assert any("verification stopped at the deadline after 2 check(s)" in n for n in res.notes)


def test_deadline_during_verification_in_g_escalates_without_rollback(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY, kit.HEALTHY, kit.HEALTHY], [])
    res = w.orchestrator().remediate(
        kit.request("g", llm=None, limits=BrainLimits(remediation_timeout_seconds=150))
    )

    assert res.outcome.escalation_reason == "timeout" and res.outcome.recovered is False
    assert res.rollbacks == [] and res.actions[0].state == "done"


def test_deadline_before_verification_rolls_back(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY])
    w.actuator.on_submit = lambda: w.clock.advance(40)  # the action itself outlasts the deadline
    res = w.orchestrator().remediate(kit.request(limits=BrainLimits(remediation_timeout_seconds=30)))

    assert res.outcome.escalation_reason == "timeout" and res.actions[0].state == "rolled_back"
    assert any("not verified (deadline): rolled back" in n for n in res.notes)
    assert [c.kind for c in res.slo_checks] == ["before", "before"]


def test_recovery_not_confirmed_by_deadline_at_is_censored(make_world: Any, kit: Any) -> None:
    # healthy from the first check, but the series (120, 140, 160 s) cannot be confirmed by T0 + 150 s
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3])
    res = w.orchestrator().remediate(kit.request(deadline_at=kit.T0 + timedelta(seconds=150)))

    out = res.outcome
    assert out.recovered is False and out.t_recovered is None and out.t_confirmed is None
    assert out.escalation_reason == "timeout"
    assert any("censored" in n for n in res.notes) and res.actions[0].state == "rolled_back"
    assert len([c for c in res.slo_checks if c.kind == "verify"]) == 2


# ---------------------------------------------------------------------------- series (ADR-025)


def test_series_recovery_after_a_transient_tail(make_world: Any, kit: Any) -> None:
    """Smoke 06.10 (bad deploy rollback, OOM restart): checks 1-2 still slow, then healthy. The
    action is a success, no rollback; the regression in the tail is not U2."""
    f, h = kit.FAULTY, kit.HEALTHY
    w = make_world([f, f, kit.COLLATERAL, f, h, h, h])
    res = w.orchestrator().remediate(kit.request(policy=kit.STAND_POLICY))

    out = res.outcome
    assert out.recovered is True and not out.escalated and out.actions_total == 1
    assert res.rollbacks == [] and w.actuator.rollback_calls == []
    (action,) = res.actions
    assert action.state == "done" and action.unsafe == [] and out.unsafe_actions == 0
    verify = [c for c in res.slo_checks if c.kind == "verify"]
    assert [c.passed for c in verify] == [False, False, True, True, True]
    assert [c.series for c in verify] == [False, False, True, True, True]
    assert out.t_recovered == verify[2].t == kit.T0 + timedelta(seconds=160)  # 3rd verify check
    assert out.t_confirmed == verify[4].t == kit.T0 + timedelta(seconds=200)  # 5th verify check
    assert w.clock.sleeps == [120, 20, 20, 20, 20]  # early stop after the series
    assert any("t_recovered" in n and "t_confirmed" in n and "5 verify check(s)" in n for n in res.notes)


def test_series_window_exhausted_rolls_back(make_world: Any, kit: Any) -> None:
    f = kit.FAULTY
    n = kit.STAND_POLICY.max_verify_checks
    script = [*kit.default_script("cartservice"), kit.abstain_reply()]
    w = make_world([f, f, *[f] * n, f], script)
    res = w.orchestrator().remediate(kit.request(policy=kit.STAND_POLICY))

    assert res.outcome.recovered is False and res.outcome.escalation_reason == "abstain: model abstained"
    assert res.actions[0].state == "rolled_back" and len(res.rollbacks) == 1
    verify = [c for c in res.slo_checks if c.kind == "verify"]
    assert len(verify) == n == 13 and [c.series for c in verify] == [False] * 10 + [True] * 3
    assert w.clock.sleeps == [120] + [20] * 12 + [120]  # T_wait, the window, the rollback settle
    feedback = w.adapters[0].calls[-1]["messages"][-1].content
    assert feedback.count("(judged series)") == 3


def test_remediate_done_run_is_idempotent(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3])
    first = w.orchestrator().remediate(kit.request())
    again = w.orchestrator().remediate(kit.request())  # new instance, same DB; no samples left

    assert again == first
    assert len(w.adapters) == 1 and len(w.actuator.requests) == 1
    with pytest.raises(RunConflictError, match="different request"):
        w.orchestrator().remediate(kit.request(mode="dry-run"))


def test_resume_awaiting_approval_after_restart(make_world: Any, kit: Any) -> None:
    f = kit.FAULTY
    samples = [f, f, f, f, f, f, f, *[kit.HEALTHY] * 3]
    w = make_world(samples, kit.default_script("cartservice"))

    def crash(_run_id: str, _timeout: float) -> None:
        raise SimulatedCrash("brain process killed while awaiting approval")

    w.hub.on_wait = crash
    req: RemediateRequest = kit.request(mode="human-approve")
    with pytest.raises(SimulatedCrash):
        w.orchestrator().remediate(req)
    first = w.adapters[0]
    assert w.deps().store.get("run-1").stage == "awaiting_approval"  # type: ignore[union-attr]

    # "restart": a new orchestrator on the same DB; round 2 gets its own scripted replies
    w.script = kit.default_script("cartservice", "restart_pod")
    orch = w.orchestrator()
    _approve_on_wait(w, orch, by="bob")
    res = orch.resume("run-1")

    assert res.outcome.recovered is True and [a.seq for a in res.actions] == [1, 2]
    assert [a["decision_seq"] for a in w.django.approvals] == [1, 2]  # decision 1 not re-requested
    assert any(n.startswith("resumed at stage awaiting_approval") for n in res.notes)
    second = w.adapters[1]
    sent_before = first.calls[-1]["messages"]
    resumed = second.calls[0]["messages"]
    assert second.calls[0]["system"] == first.calls[0]["system"]
    assert resumed[: len(sent_before)] == sent_before  # identical message prefix
    assert resumed[len(sent_before)].role == "assistant" and resumed[-1].role == "user"
    assert res.agent is not None and len(res.agent.decisions) == 2


def test_resume_mid_acting_does_not_execute_twice(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3], crash_after_submit={1})
    with pytest.raises(SimulatedCrash):
        w.orchestrator().remediate(kit.request())
    assert w.deps().store.get("run-1").stage == "acting"  # type: ignore[union-attr]

    res = w.orchestrator().resume("run-1")
    assert res.outcome.recovered is True and len(res.actions) == 1
    assert [r.seq for r in w.actuator.requests] == [1, 1] and len(w.actuator.executions) == 1
    assert len([c for c in res.slo_checks if c.kind == "before"]) == 2  # fresh "before" not re-measured


def _crash_at_rollback(make_world: Any, kit: Any, deadline_at: Any) -> Any:
    """A run whose verification failed and whose brain died right before the rollback call."""
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.FAULTY] * 3, kit.FAULTY])
    real_rollback = w.actuator.rollback
    crashed: list[str] = []

    def crash_once(action_id: str) -> Any:
        if not crashed:
            crashed.append(action_id)
            raise SimulatedCrash("brain died before the rollback")
        return real_rollback(action_id)

    w.actuator.rollback = crash_once
    with pytest.raises(SimulatedCrash):
        w.orchestrator().remediate(kit.request(deadline_at=deadline_at))
    assert w.deps().store.get("run-1").stage == "rollback"
    return w


def test_stale_resume_is_abandoned_without_rollback(make_world: Any, kit: Any) -> None:
    deadline_at = kit.T0 + timedelta(seconds=1000)
    w = _crash_at_rollback(make_world, kit, deadline_at)
    w.clock.now = deadline_at + timedelta(seconds=STALE_RESUME_GRACE_SECONDS + 1)
    res = w.orchestrator().resume("run-1")

    out = res.outcome
    assert out.escalation_reason == "stale_resume" and out.status == "error" and out.recovered is None
    assert w.actuator.rollback_calls == [] and res.rollbacks == []  # no stale undo
    (action,) = res.actions
    assert action.state == "done" and len(w.actuator.requests) == 1
    assert any("left as it is: not rolled back" in n for n in res.notes)
    assert w.deps().store.get("run-1").stage == "done"
    assert w.orchestrator().resume("run-1").outcome == out  # idempotent: the stored result


def test_resume_within_stale_grace_still_rolls_back(make_world: Any, kit: Any) -> None:
    deadline_at = kit.T0 + timedelta(seconds=1000)
    w = _crash_at_rollback(make_world, kit, deadline_at)
    w.clock.now = deadline_at + timedelta(seconds=STALE_RESUME_GRACE_SECONDS - 1)
    res = w.orchestrator().resume("run-1")

    assert res.outcome.escalation_reason == "timeout" and res.outcome.status == "completed"
    (action,) = res.actions
    assert w.actuator.rollback_calls == [action.action_id] and action.state == "rolled_back"


def test_open_runs_listed_for_startup_resume(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3], crash_after_submit={1})
    orch = w.orchestrator()
    with pytest.raises(SimulatedCrash):
        orch.remediate(kit.request())
    assert orch.open_run_ids() == ["run-1"]
    orch.resume("run-1")
    assert orch.open_run_ids() == []


def test_inprocess_entry_point_owns_its_runs(make_world: Any, kit: Any, tmp_path: Path) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3], crash_after_submit={1})
    store = StageStore(f"sqlite:///{tmp_path / 'runner-brain.db'}", clock=w.clock)
    with pytest.raises(SimulatedCrash):
        remediate(kit.request(), w.deps(), store=store)
    stored = store.get("run-1")
    assert stored is not None and stored.owner.startswith("inprocess:")

    http = Orchestrator(w.deps())
    http.store = store  # an HTTP orchestrator on the same DB must not take the in-process run
    assert http.open_run_ids() == []
    with pytest.raises(RunConflictError, match="driven by inprocess"):
        http.remediate(kit.request())

    res = remediate(kit.request(), w.deps(), store=store)
    assert res.outcome.recovered is True and res.config["brain"]["owner"] == "inprocess"
    with pytest.raises(ValueError, match="human-approve needs the brain HTTP service"):
        remediate(kit.request(mode="human-approve", run_id="run-2"), w.deps(), store=store)


def test_llm_unavailable_is_an_error(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY])

    def boom(name: str, llms: Any) -> Any:
        raise RuntimeError("no SDK")

    w.adapter_factory = boom  # type: ignore[method-assign]
    res = w.orchestrator().remediate(kit.request())
    assert res.outcome.status == "error" and res.outcome.escalation_reason == "llm_unavailable"
    assert res.outcome.recovered is None


def test_revisions_at_start_reach_the_brief(make_world: Any, kit: Any) -> None:
    w = make_world([kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3])
    orch = w.orchestrator()
    orch.remediate(kit.request(revisions_at_start={"cartservice": 4, "frontend": 2}))
    stored = orch.store.get("run-1")
    assert stored is not None
    state = RunState.model_validate_json(stored.payload_json)
    assert state.brief is not None and state.brief.revisions_at_start == {"cartservice": 4, "frontend": 2}


# ------------------------------------------------------------ re-check after rollback (ADR-026)


def test_failed_action_rolled_back_then_healthy_series_recovers_after_rollback(
    make_world: Any, kit: Any
) -> None:
    """smoke2: scale_up `failed` (Deployment not Ready), rolled back; the post-rollback measurement is
    healthy, the re-check series without a new action confirms it: recovered, but after rollback."""
    w = make_world([kit.FAULTY, kit.FAULTY, kit.HEALTHY, *[kit.HEALTHY] * 3], outcomes={1: "failed"})
    res = w.orchestrator().remediate(kit.request())

    out = res.outcome
    assert out.status == "completed" and out.recovered is True and not out.escalated
    assert out.recovered_after_rollback is True and out.actions_total == 1
    (a1,) = res.actions
    assert a1.state == "rolled_back" and res.rollbacks[0].slo_restored is True
    assert [c.kind for c in res.slo_checks] == ["before"] * 6  # no verify: the action failed
    assert all(c.action_id is None for c in res.slo_checks)
    assert out.t_recovered == res.slo_checks[3].t and out.t_confirmed == res.slo_checks[5].t
    tw, step = kit.POLICY.t_wait_seconds, kit.POLICY.check_interval_seconds
    assert w.clock.sleeps == [tw, 0, step, step]  # settle (= T_wait), then the series without T_wait
    assert any("recovered after rollback (not by a valid action)" in n for n in res.notes)
    assert len(w.actuator.executions) == 1 and res.agent is not None and len(res.agent.decisions) == 1
    assert len(w.adapters[0].calls) == 3  # no second decision round


def test_verify_fail_rollback_healthy_but_series_fails_then_next_decision(make_world: Any, kit: Any) -> None:
    script = kit.default_script("cartservice") + kit.default_script("cartservice", "restart_pod")
    h, f = kit.HEALTHY, kit.FAULTY
    samples = [f, f, f, f, f, h, h, f, h, f, h, h, h]
    w = make_world(samples, script)
    res = w.orchestrator().remediate(kit.request())

    out = res.outcome
    assert out.recovered is True and out.recovered_after_rollback is False and out.actions_total == 2
    a1, a2 = res.actions
    assert a1.state == "rolled_back" and a2.state == "done"
    kinds = ["before", "before", *["verify"] * 3, "before", *["before"] * 3, "before", *["verify"] * 3]
    assert [c.kind for c in res.slo_checks] == kinds
    recheck = res.slo_checks[6:9]
    assert all(c.action_id is None for c in recheck) and [c.passed for c in recheck] == [True, False, True]
    assert out.t_recovered == res.slo_checks[10].t
    assert any("no 3 consecutive healthy checks" in n for n in res.notes)
    feedback = w.adapters[0].calls[3]["messages"][-1].content
    t_latest = recheck[-1].t.isoformat(timespec="seconds")
    assert f"The latest SLO measurement, at {t_latest}, shows the SLO is healthy:" in feedback
    assert "checked again WITHOUT a new action" in feedback and "That series was not confirmed" in feedback
    assert "re-check series without a new action did not reach 3 consecutive healthy" in feedback
    assert "SLO right before the action" in feedback  # the original before stays next to it


def test_feedback_shows_the_violated_post_rollback_measurement(make_world: Any, kit: Any) -> None:
    script = kit.default_script("cartservice") + kit.default_script("cartservice", "restart_pod")
    samples = [kit.FAULTY, kit.FAULTY, *[kit.FAULTY] * 3, kit.FAULTY, kit.FAULTY, *[kit.HEALTHY] * 3]
    w = make_world(samples, script)
    res = w.orchestrator().remediate(kit.request())

    assert res.outcome.recovered is True and res.outcome.recovered_after_rollback is False
    feedback = w.adapters[0].calls[3]["messages"][-1].content
    t_after = res.slo_checks[5].t.isoformat(timespec="seconds")
    assert f"The latest SLO measurement, at {t_after}, shows the SLO is violated:" in feedback
    assert "- frontend p99 latency: 200.0 ms" in feedback and "The incident is not resolved." in feedback
    assert "WITHOUT a new action" not in feedback and "Earlier tool results stay citable" in feedback


def test_post_rollback_regression_skips_the_recheck(make_world: Any, kit: Any) -> None:
    """frontend healthy after the rollback, but a service healthy before the action is not: no re-check."""
    script = kit.default_script("cartservice") + kit.default_script("cartservice", "restart_pod")
    regressed = {**kit.HEALTHY, "currencyservice": (90.0, 0.0)}
    samples = [kit.FAULTY, kit.FAULTY, *[kit.FAULTY] * 3, regressed, kit.FAULTY, *[kit.HEALTHY] * 3]
    w = make_world(samples, script)
    res = w.orchestrator().remediate(kit.request())

    assert res.outcome.recovered is True and res.outcome.recovered_after_rollback is False
    assert len(res.actions) == 2 and len(res.slo_checks) == 10  # no re-check checks
    feedback = w.adapters[0].calls[3]["messages"][-1].content
    assert "shows the SLO is healthy" in feedback
    assert "services healthy before the action are unhealthy now: currencyservice" in feedback


def test_recheck_cut_by_the_deadline_is_a_timeout(make_world: Any, kit: Any) -> None:
    tw = kit.POLICY.t_wait_seconds
    limits = BrainLimits(remediation_timeout_seconds=tw + 30)  # the series needs 2 more intervals
    w = make_world([kit.FAULTY, kit.FAULTY, kit.HEALTHY, kit.HEALTHY, kit.HEALTHY], outcomes={1: "failed"})
    res = w.orchestrator().remediate(kit.request(limits=limits))

    out = res.outcome
    assert out.escalation_reason == "timeout" and out.recovered is False
    assert out.recovered_after_rollback is False
    assert any("re-check after the rollback" in n and "deadline" in n for n in res.notes)
