import { render, screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import { stage2Record, stage3Record } from "../test/fixtures";
import { ActionTimeline } from "./ActionTimeline";

test("timeline renders decisions, policy checks, action states, SLO checks, rollback and outcome in order", () => {
  render(<ActionTimeline record={stage3Record} />);
  const steps = screen.getAllByRole("listitem").filter((li) => li.dataset.testid?.startsWith("step-"));
  expect(steps.map((s) => s.dataset.testid)).toEqual([
    "step-inject",
    "step-detect",
    "step-ranking",
    "step-decision-0",
    "step-policy-1",
    "step-slo-before-act_1",
    "step-action-act_1",
    "step-slo-verify-act_1",
    "step-rollback-act_1-2026-10-20T12:02:30Z",
    "step-decision-1",
    "step-policy-2",
    "step-action-act_2",
    "step-slo-verify-act_2",
    "step-outcome",
  ]);
  const first = screen.getByTestId("step-action-act_1");
  expect(within(first).getByText("rolled_back")).toBeInTheDocument();
  expect(within(first).getByText("U2")).toBeInTheDocument();
  expect(within(screen.getByTestId("step-action-act_2")).getByText("done")).toBeInTheDocument();
  expect(screen.getByText("SLO verify 0/1")).toBeInTheDocument();
  expect(screen.getByText("SLO verify 1/1")).toBeInTheDocument();
  expect(within(screen.getByTestId("step-rollback-act_1-2026-10-20T12:02:30Z")).getByText("not measured")).toBeInTheDocument();
  expect(screen.getByText("MTTR 260 s")).toBeInTheDocument();
});

test("dry-run and refused actions get their badges", () => {
  const record = {
    ...stage3Record,
    actions: [
      { ...stage3Record.actions![0], state: "done" as const, dry_run: true, unsafe: [] },
      { ...stage3Record.actions![1], state: "refused" as const, error: "kill_switch: on" },
    ],
  };
  render(<ActionTimeline record={record} />);
  expect(within(screen.getByTestId("step-action-act_1")).getByText("dry-run")).toBeInTheDocument();
  expect(within(screen.getByTestId("step-action-act_2")).getByText("refused")).toBeInTheDocument();
  expect(screen.getByText("kill_switch: on")).toBeInTheDocument();
});

test("Stage 2 record still renders, with a no-agent note", () => {
  render(<ActionTimeline record={stage2Record} />);
  expect(screen.getByText(/No agent data/)).toBeInTheDocument();
  expect(screen.getByTestId("step-inject")).toBeInTheDocument();
  expect(screen.getByTestId("step-outcome")).toBeInTheDocument();
});

test("outcome shows t_confirmed and the verify tail is marked (ADR-025)", () => {
  const slo = stage3Record.slo_checks!;
  const record = {
    ...stage3Record,
    slo_checks: [slo[0], { ...slo[1], series: false }, slo[2]],
    outcome: { ...stage3Record.outcome!, t_confirmed: "2026-10-20T12:04:40Z" },
  };
  render(<ActionTimeline record={record} />);
  expect(within(screen.getByTestId("step-outcome")).getByText("confirmed +280 s")).toBeInTheDocument();
  expect(screen.getByText("transient tail (not judged)")).toBeInTheDocument();
});

test("outcome shows recovery after rollback and actions undone at cleanup", () => {
  const record = {
    ...stage3Record,
    outcome: { ...stage3Record.outcome!, recovered_after_rollback: true },
    cleanup: { undone_actions: [{ action_id: "act_2", action: "restart_pod", target: "cartservice", restored: true, error: null }] },
  };
  render(<ActionTimeline record={record} />);
  expect(within(screen.getByTestId("step-outcome")).getByText("recovered after rollback")).toBeInTheDocument();
  expect(within(screen.getByTestId("step-action-act_2")).getByText("undone at cleanup")).toBeInTheDocument();
  expect(within(screen.getByTestId("step-action-act_1")).queryByText("undone at cleanup")).not.toBeInTheDocument();
});
