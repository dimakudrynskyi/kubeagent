import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { stage3Record } from "../test/fixtures";
import { AgentPanel } from "./AgentTrace";
import { SloChecks } from "./SloChecks";

test("agent panel: decisions per round, citations link to tool calls, transcript expands", () => {
  render(<AgentPanel agent={stage3Record.agent} />);
  expect(screen.getByText("round 1")).toBeInTheDocument();
  expect(screen.getByText("round 2")).toBeInTheDocument();
  expect(screen.getByText("tool_calls")).toBeInTheDocument(); // limits hit
  fireEvent.click(screen.getAllByRole("button", { name: "#2" })[0]);
  expect(document.getElementById("tool-call-2")).toHaveAttribute("data-highlighted", "true");
  expect(screen.getByText("timeout")).toBeInTheDocument();
  fireEvent.click(screen.getByText(/Show transcript/));
  expect(screen.getByText("You are the remediation agent.")).toBeInTheDocument();
  expect(screen.getByText(/get_service_metrics\(\{"service":"cartservice"\}\)/)).toBeInTheDocument();
});

test("no agent data for Stage 2 records", () => {
  render(<AgentPanel agent={undefined} />);
  expect(screen.getByText(/No agent data/)).toBeInTheDocument();
});

test("SLO table shows the 429 shed rate or 'not measured'", () => {
  render(<SloChecks record={stage3Record} />);
  expect(screen.getAllByText("not measured")).toHaveLength(2);
  expect(screen.getByText("10.00 %")).toBeInTheDocument();
  expect(screen.getByText("3.60")).toBeInTheDocument(); // 90 / 25 × baseline
});

test("SLO table: p99 floor in the bound, series badge and dimmed tail (ADR-025)", () => {
  const verify = (seq: number, p99: number, series: boolean) => ({
    seq,
    t: `2026-10-20T12:0${seq}:00Z`,
    kind: "verify" as const,
    action_id: "act_1",
    p99_ms: { frontend: p99 },
    error_rate: { frontend: 0 },
    shed_rate_429: null,
    unhealthy: p99 > 35 ? ["frontend"] : [],
    no_data: [],
    passed: p99 <= 35,
    series,
  });
  const record = {
    ...stage3Record,
    config_snapshot: { policy: { p99_factor: 1.2, error_rate: 0.01, p99_floor_ms: 10 } },
    slo_checks: [verify(1, 90, false), verify(2, 30, true), verify(3, 31, true), verify(4, 29, true)],
  };
  render(<SloChecks record={record} />);
  expect(screen.getByText(/max\(1\.2 × baseline, baseline \+ 10 ms\)/)).toBeInTheDocument();
  expect(screen.getByText(/bound 35\.0 ms/)).toBeInTheDocument(); // max(30, 35) at baseline 25 ms
  expect(screen.getAllByText("series")).toHaveLength(3);
  expect(screen.getByTestId("slo-row-1")).toHaveClass("opacity-60");
  expect(screen.getByTestId("slo-row-2")).not.toHaveClass("opacity-60");
});

test("SLO table: older records (no floor, no series flags) keep the plain bound and no badges", () => {
  render(<SloChecks record={stage3Record} />);
  expect(screen.getByText(/p99 ≤ 1\.2 × baseline p99/)).toBeInTheDocument();
  expect(screen.queryByText("series")).not.toBeInTheDocument();
});

test("SLO table: services with insufficient data are not shown as healthy (ADR-027)", () => {
  const record = {
    ...stage3Record,
    config_snapshot: { policy: { p99_factor: 1.2, error_rate: 0.01, min_calls_per_window: 60 } },
    slo_checks: [
      {
        seq: 1,
        t: "2026-10-20T12:02:00Z",
        kind: "verify" as const,
        action_id: "act_1",
        p99_ms: { frontend: 26, emailservice: 5 },
        error_rate: { frontend: 0, emailservice: 0 },
        shed_rate_429: null,
        unhealthy: [],
        no_data: [],
        calls: { frontend: 900, emailservice: 12 },
        insufficient_data: ["emailservice"],
        passed: true,
      },
    ],
  };
  render(<SloChecks record={record} />);
  fireEvent.click(screen.getByTestId("slo-row-1"));
  expect(screen.getByText("insufficient data (calls < 60: 12)")).toBeInTheDocument();
  expect(screen.getByText("healthy")).toBeInTheDocument(); // frontend only
  expect(screen.getByText("insufficient: emailservice")).toBeInTheDocument();
});
