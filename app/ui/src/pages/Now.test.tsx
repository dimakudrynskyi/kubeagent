import { act, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { LiveRun, LiveState } from "../api";
import { FakeWebSocket } from "../test/setup";
import { mockFetch, renderWithClient } from "../test/utils";
import { NowPage } from "./Now";

afterEach(() => vi.unstubAllGlobals());

const RUN = "20261020T120000Z-cpu_stress-cartservice-full-01";
const T0 = "2026-10-20T12:00:00Z";

const run = (over: Partial<LiveRun> = {}): LiveRun => ({
  run_id: RUN,
  source: "runner",
  experiment_id: "stage3-matrix",
  scenario_id: "cpu_stress-cartservice",
  fault_type: "cpu_stress",
  target: "cartservice",
  configuration: "full",
  llm: "claude",
  mode: "human-approve",
  stage: "awaiting_approval",
  stages: [
    { stage: "queued", t: T0, detail: {}, source: "runner" },
    { stage: "ranked", t: "2026-10-20T12:02:00Z", detail: { top3: ["cartservice", "redis-cart", "frontend"] }, source: "runner" },
    { stage: "remediating", t: "2026-10-20T12:02:01Z", detail: {}, source: "runner" },
    { stage: "awaiting_approval", t: "2026-10-20T12:02:30Z", detail: { action: "scale_up" }, source: "brain" },
  ],
  t_started: T0,
  t_updated: "2026-10-20T12:02:30Z",
  status: "active",
  incident: null,
  ...over,
});

const state = (over: Partial<LiveState> = {}): LiveState => ({
  runs: [],
  runner: { active_run: null, active_stage: null },
  kill_switch: { enabled: false, reason: "", changed_at: null, changed_by: null, env_override: false },
  approvals_pending: 0,
  chaos_active: [],
  budget: { spent_today_usd: 0.12, spent_total_usd: 3.4 },
  ...over,
});

const routes = (live: LiveState) => [
  { path: "/api/control/live", body: live },
  { path: "/api/control/kill-switch", body: { enabled: false, reason: "", changed_at: null, changed_by: null, env_override: false } },
];

describe("NowPage", () => {
  it("(a) shows a quiet stand when no run is active", async () => {
    mockFetch(routes(state()));
    renderWithClient(<NowPage />);
    expect(await screen.findByText("The stand is quiet")).toBeInTheDocument();
    expect(screen.getByText(/runner idle/)).toBeInTheDocument();
    expect(screen.getByText("$0.120 today")).toBeInTheDocument();
    expect(screen.getByText("$3.400 total")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: /kill switch: off/ })).toBeInTheDocument();
  });

  it("(b) a run awaiting approval links to its approval and marks the current step", async () => {
    mockFetch(routes(state({ runs: [run()], approvals_pending: 1, runner: { active_run: RUN, active_stage: "remediating" } })));
    renderWithClient(<NowPage />);
    const link = await screen.findByRole("link", { name: "Open approval" });
    expect(link).toHaveAttribute("href", `/approvals?run_id=${encodeURIComponent(RUN)}`);
    const card = screen.getByRole("article", { name: `run ${RUN}` });
    expect(within(card).getByText("Awaiting approval").closest("li")).toHaveAttribute("aria-current", "step");
    expect(within(card).getByText("Remediating").closest("li")).not.toHaveAttribute("aria-current");
    expect(screen.getByText("running")).toBeInTheDocument();
    expect(screen.getByText('{"action":"scale_up"}')).toBeInTheDocument();
    expect(screen.getByText("cpu_stress → cartservice · full · claude · human-approve")).toBeInTheDocument();
  });

  it("(c) a silent run is shown as stale", async () => {
    mockFetch(routes(state({ runs: [run({ status: "stale", stage: "detecting", stages: [{ stage: "detecting", t: T0, detail: {}, source: "runner" }] })] })));
    renderWithClient(<NowPage />);
    const card = await screen.findByRole("article", { name: `run ${RUN}` });
    expect(within(card).getByText("stale")).toBeInTheDocument();
    expect(within(card).getByText("Detecting").closest("li")).toHaveAttribute("aria-current", "step");
  });

  it("(d) a stage event patches the run without a refetch", async () => {
    const fetch = mockFetch(routes(state({ runs: [run()], approvals_pending: 1 })));
    renderWithClient(<NowPage />);
    await screen.findByRole("link", { name: "Open approval" });
    const calls = fetch.mock.calls.filter(([u]) => String(u) === "/api/control/live").length;
    act(() =>
      FakeWebSocket.emit({ kind: "incident.stage", run_id: RUN, stage: "acting", detail: { action: "restart_pod", target: "cartservice" }, source: "brain", t: "2026-10-20T12:03:00Z" }),
    );
    expect(await screen.findByText("restart_pod → cartservice")).toBeInTheDocument();
    expect(screen.getByText("Executing the action").closest("li")).toHaveAttribute("aria-current", "step");
    expect(screen.queryByRole("link", { name: "Open approval" })).not.toBeInTheDocument();
    expect(fetch.mock.calls.filter(([u]) => String(u) === "/api/control/live").length).toBe(calls);

    // an unknown run is inserted as active; its terminal stage moves it to "Recently finished"
    const other = "20261020T130000Z-memory_stress-adservice-full-01";
    act(() => FakeWebSocket.emit({ kind: "incident.stage", run_id: other, stage: "baseline", detail: { fault_type: "memory_stress", target: "adservice" }, source: "runner", t: "2026-10-20T13:00:00Z" }));
    const card = await screen.findByRole("article", { name: `run ${other}` });
    expect(within(card).getByText("Measuring baseline").closest("li")).toHaveAttribute("aria-current", "step");
    act(() => FakeWebSocket.emit({ kind: "incident.stage", run_id: other, stage: "record_written", detail: {}, source: "runner", t: "2026-10-20T13:09:00Z" }));
    expect(await screen.findByRole("link", { name: other })).toBeInTheDocument();
    expect(screen.queryByRole("article", { name: `run ${other}` })).not.toBeInTheDocument();
    expect(fetch.mock.calls.filter(([u]) => String(u) === "/api/control/live").length).toBe(calls);
  });

  const brainRun = (names: string[], mode = "auto") =>
    run({
      mode,
      stage: names.at(-1)!,
      stages: [
        { stage: "queued", t: T0, detail: {}, source: "runner" },
        { stage: "remediating", t: T0, detail: {}, source: "runner" },
        ...names.map((stage) => ({ stage, t: T0, detail: {}, source: "brain" })),
      ],
    });
  const stepOf = (card: HTMLElement, label: string) => within(card).queryByText(label)?.closest("li") ?? null;

  it("the brain segment shows only observed stages (auto mode, no rollback)", async () => {
    mockFetch(routes(state({ runs: [brainRun(["slo_before", "deciding", "policy", "acting", "verifying"])] })));
    renderWithClient(<NowPage />);
    const card = await screen.findByRole("article", { name: `run ${RUN}` });
    expect(stepOf(card, "Verifying the SLO")).toHaveAttribute("aria-current", "step");
    expect(stepOf(card, "Rolling back")).toBeNull();
    expect(stepOf(card, "Awaiting approval")).toBeNull();
    expect(stepOf(card, "Remediation done")).toBeNull();
    expect(within(stepOf(card, "Executing the action")!).getByTestId("step-done")).toBeInTheDocument();
    expect(stepOf(card, "Cleaning up")).not.toBeNull(); // runner stages after remediating stay in place
  });

  it.each([
    ["rollback then verifying", ["slo_before", "deciding", "policy", "acting", "rollback", "verifying"]],
    ["verifying, rollback, verifying again", ["slo_before", "deciding", "policy", "acting", "verifying", "rollback", "verifying"]],
  ])("an observed rollback is a done step before the current Verifying (%s)", async (_, names) => {
    mockFetch(routes(state({ runs: [brainRun(names)] })));
    renderWithClient(<NowPage />);
    const card = await screen.findByRole("article", { name: `run ${RUN}` });
    expect(within(stepOf(card, "Rolling back")!).getByTestId("step-done")).toBeInTheDocument();
    expect(stepOf(card, "Verifying the SLO")).toHaveAttribute("aria-current", "step");
    expect(within(card).getAllByText("Verifying the SLO")).toHaveLength(1);
  });

  it("detail lines follow the brain payloads and stay within 120 chars", async () => {
    const at = (stage: string, detail: unknown, id: string) =>
      run({ run_id: id, stage, stages: [{ stage: "remediating", t: T0, detail: {}, source: "runner" }, { stage, t: T0, detail, source: "brain" }] });
    mockFetch(
      routes(
        state({
          runs: [
            at("done", { recovered: true, escalation_reason: "", status: "completed" }, "r-done"),
            at("policy", { passed: false, failed_rules: ["P2"] }, "r-policy"),
            at("deciding", { note: "x".repeat(300) }, "r-long"),
          ],
        }),
      ),
    );
    renderWithClient(<NowPage />);
    expect(await screen.findByText("recovered: yes (completed)")).toBeInTheDocument();
    expect(screen.getByText("policy passed: false")).toBeInTheDocument();
    const long = within(screen.getByRole("article", { name: "run r-long" })).getByText(/^\{"note":"x+…$/);
    expect(long.textContent).toHaveLength(120);
  });

  it("(e) a finished run is listed under Recently finished with a link to its record", async () => {
    mockFetch(routes(state({ runs: [run({ status: "done", stage: "record_written", t_updated: "2026-10-20T12:09:00Z", incident: 42 })] })));
    renderWithClient(<NowPage />);
    expect(await screen.findByText("Recently finished")).toBeInTheDocument();
    const link = screen.getByRole("link", { name: RUN });
    expect(link.getAttribute("href")).toMatch(new RegExp(`^/incidents/${RUN}(\\?|$)`));
    expect(screen.getByText("12:09:00")).toBeInTheDocument();
    expect(screen.getByText("The stand is quiet")).toBeInTheDocument();
  });

  it("non-staff see n/a instead of the kill-switch control", async () => {
    mockFetch([{ path: "/api/control/live", body: state({ runner: null, kill_switch: null, budget: null }) }]);
    renderWithClient(<NowPage />, { me: { username: "viewer", is_staff: false } });
    expect(await screen.findByText("The stand is quiet")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /kill switch/ })).not.toBeInTheDocument();
    expect(screen.getAllByText("n/a").length).toBeGreaterThanOrEqual(3);
  });

  it("a first-load failure shows the error state", async () => {
    mockFetch([{ path: "/api/control/live", status: 503, body: { detail: "db down" } }]);
    renderWithClient(<NowPage />);
    expect(await screen.findByText("Live state unavailable")).toBeInTheDocument();
  });
});
