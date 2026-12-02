import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ExperimentSummary, Incident, RemediationRow } from "../api";
import { useFreshness } from "../lib/freshness";
import { mockFetch, renderWithClient } from "../test/utils";
import { IncidentsPage } from "./Incidents";

afterEach(() => vi.unstubAllGlobals());

const incident = (over: Partial<Incident> = {}): Incident => ({
  run_id: "20261020T120000Z-cpu_stress-cartservice-full-01",
  experiment_id: "stage3-matrix",
  configuration: "full",
  seq: 1,
  scenario_id: "cpu_stress-cartservice",
  fault_type: "cpu_stress",
  target: "cartservice",
  llm: "claude",
  t_created: "2026-10-20T12:00:00Z",
  t_inject: "2026-10-20T12:00:00Z",
  t_detect: "2026-10-20T12:03:39Z",
  trigger: "slo_breach",
  detection_latency_s: 219,
  rank_of_truth: 1,
  top3: ["cartservice", "redis-cart", "frontend"],
  outcome_status: "completed",
  recovered: true,
  mttr_s: 95,
  escalated: false,
  actions_count: 1,
  cost_usd: 0.0123,
  ...over,
});

const row = (over: Partial<RemediationRow> = {}): RemediationRow => ({
  configuration: "full",
  llm: "claude",
  n: 10,
  scored: 10,
  recovery_defined: 8,
  recovered: 6,
  recovered_share: 0.75,
  mttr_median_s: 88,
  executed_live: 10,
  unsafe_actions: 0,
  unsafe_share: 0,
  ...over,
});

const experiment = (over: Partial<ExperimentSummary> = {}): ExperimentSummary => ({
  experiment_id: "stage3-matrix",
  n: 40,
  remediation: [row(), row({ llm: "gemini", recovery_defined: 2, recovered: 2, recovered_share: 1, mttr_median_s: 70 }), row({ configuration: "d", llm: "", recovery_defined: 0, recovered: 0, recovered_share: null, mttr_median_s: null })],
  metrics: { overall: { ac1: 0.625 }, by_fault_type: {}, by_configuration: {} },
  ...over,
});

const page = (results: Incident[]) => ({ count: results.length, next: null, previous: null, results });

describe("IncidentsPage", () => {
  it("shows no KPI row without experiment_id", async () => {
    mockFetch([
      { path: "/api/incidents/", body: page([incident()]) },
      { path: "/api/experiments", body: [experiment()] },
    ]);
    renderWithClient(<IncidentsPage />, { initialEntries: ["/incidents"] });
    await screen.findByText("slo_breach · 219 s");
    expect(screen.queryByText(/AC@1/)).toBeNull();
  });

  it("shows the KPI row for a known experiment_id", async () => {
    mockFetch([
      { path: "/api/incidents/", body: page([incident()]) },
      { path: "/api/experiments", body: [experiment()] },
    ]);
    renderWithClient(<IncidentsPage />, { initialEntries: ["/incidents?experiment_id=stage3-matrix"] });
    expect(await screen.findByText(/AC@1/)).toBeInTheDocument();
    expect(screen.getByText("62.5 %")).toBeInTheDocument(); // AC@1
    expect(screen.getByText("80.0 %")).toBeInTheDocument(); // (6 + 2) / (8 + 2)
    expect(screen.getByText("40")).toBeInTheDocument(); // incidents
    expect(screen.getByText("88 s")).toBeInTheDocument(); // median MTTR of the first full row
  });

  it("falls back to dashes when there is no full row", async () => {
    mockFetch([
      { path: "/api/incidents/", body: page([incident()]) },
      { path: "/api/experiments", body: [experiment({ remediation: [row({ configuration: "d", recovery_defined: 0, recovered: 0 })], metrics: { overall: {}, by_fault_type: {}, by_configuration: {} } })] },
    ]);
    renderWithClient(<IncidentsPage />, { initialEntries: ["/incidents?experiment_id=stage3-matrix"] });
    expect(await screen.findByText("full method only")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(3);
  });

  it("hides the KPI row when the experiment is unknown", async () => {
    mockFetch([
      { path: "/api/incidents/", body: page([incident()]) },
      { path: "/api/experiments", body: [experiment()] },
    ]);
    renderWithClient(<IncidentsPage />, { initialEntries: ["/incidents?experiment_id=other"] });
    await screen.findByText("experiment_id: other");
    await screen.findByText("slo_breach · 219 s");
    expect(screen.queryByText(/AC@1/)).toBeNull();
  });

  it("renders a removable chip per active filter and resets the page", async () => {
    const fetchMock = mockFetch([
      { path: "/api/incidents/", body: { count: 120, next: "x", previous: "y", results: [incident()] } },
      { path: "/api/experiments", body: [] },
    ]);
    renderWithClient(<IncidentsPage />, { initialEntries: ["/incidents?fault_type=cpu_stress&target=cartservice&page=2"] });
    expect(await screen.findByText("fault_type: cpu_stress")).toBeInTheDocument();
    expect(screen.getByText("target: cartservice")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Clear fault_type" }));
    await waitFor(() => expect(screen.queryByText("fault_type: cpu_stress")).toBeNull());
    expect(screen.getByText("target: cartservice")).toBeInTheDocument();
    const last = String(fetchMock.mock.calls.at(-1)?.[0]);
    expect(last).not.toContain("fault_type");
    expect(last).toContain("target=cartservice");
    expect(last).toContain("page=1"); // reset from page 2
  });

  it("offers llm and scenario selects built from the page plus the URL value", async () => {
    mockFetch([
      { path: "/api/incidents/", body: page([incident(), incident({ run_id: "r2", llm: "gemini", scenario_id: "memory_stress-cartservice" })]) },
      { path: "/api/experiments", body: [] },
    ]);
    renderWithClient(<IncidentsPage />, { initialEntries: ["/incidents?llm=ollama"] });
    const llm = await screen.findByRole("combobox", { name: "llm" });
    await waitFor(() => expect(within(llm).getAllByRole("option").map((o) => o.textContent)).toEqual(["all LLMs", "claude", "gemini", "ollama"]));
    const sc = screen.getByRole("combobox", { name: "scenario_id" });
    expect(within(sc).getAllByRole("option").map((o) => o.textContent)).toEqual(["all scenarios", "cpu_stress-cartservice", "memory_stress-cartservice"]);
  });

  it("sends scenario_id to the server and renders the response rows unfiltered", async () => {
    const fetchMock = mockFetch([
      { path: "/api/incidents/", body: page([incident({ run_id: "r1" }), incident({ run_id: "r2", scenario_id: "memory_stress-cartservice" })]) },
      { path: "/api/experiments", body: [] },
    ]);
    renderWithClient(<IncidentsPage />, { initialEntries: ["/incidents?scenario_id=cpu_stress-cartservice"] });
    await screen.findByText("r1");
    expect(screen.getByText("r2")).toBeInTheDocument();
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain("scenario_id=cpu_stress-cartservice");
  });

  it("renders the row cells", async () => {
    mockFetch([
      { path: "/api/incidents/", body: page([incident({ actions_count: 3 })]) },
      { path: "/api/experiments", body: [] },
    ]);
    renderWithClient(<IncidentsPage />, { initialEntries: ["/incidents"] });
    const tr = (await screen.findByText("slo_breach · 219 s")).closest("tr") as HTMLElement;
    expect(tr).toHaveClass("h-9");
    const cells = within(tr);
    expect(cells.getByText("claude")).toBeInTheDocument();
    expect(cells.getByText("1", { selector: "td" })).toBeInTheDocument(); // rank of truth
    expect(cells.getByText("3", { selector: "td" })).toBeInTheDocument(); // actions_count
    expect(cells.getByText("95 s")).toBeInTheDocument();
    expect(cells.getByText("$0.012")).toBeInTheDocument();
    expect(cells.getByText("cpu_stress →")).toBeInTheDocument();
    expect(cells.getByText("slo_breach · 219 s")).toBeInTheDocument();
    expect(cells.getByRole("link")).toHaveAttribute("href", expect.stringContaining("experiment=stage3-matrix"));
    expect(cells.getByRole("link").closest("td")).toHaveAttribute("title", "stage3-matrix");
    expect(cells.queryByText("stage3-matrix")).toBeNull(); // no second line in the run cell
    expect(screen.getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["status", "run", "fault → target", "config", "LLM", "trigger · detect", "rank", "actions", "MTTR", "cost"]);
  });

  describe("error policy", () => {
    const makeClient = () => new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const mount = (client: QueryClient) =>
      render(
        <QueryClientProvider client={client}>
          <MemoryRouter initialEntries={["/incidents"]}>
            <IncidentsPage />
            <Probe />
          </MemoryRouter>
        </QueryClientProvider>,
      );
    const Probe = () => <span data-testid="fresh">{useFreshness().last?.key ?? "none"}</span>;

    it("keeps the rows and shows a badge when a refetch fails", async () => {
      let calls = 0;
      vi.stubGlobal(
        "fetch",
        vi.fn(async (input: RequestInfo | URL) => {
          const url = String(input).split("?")[0];
          if (url === "/api/experiments") return new Response("[]", { status: 200 });
          calls += 1;
          return calls === 1 ? new Response(JSON.stringify(page([incident()])), { status: 200 }) : new Response(JSON.stringify({ detail: "db down" }), { status: 500 });
        }),
      );
      const client = makeClient();
      mount(client);
      await screen.findByText("slo_breach · 219 s");
      await act(() => client.refetchQueries({ queryKey: ["incidents"] }));
      expect(await screen.findByText(/refresh failed: .*db down/)).toBeInTheDocument();
      expect(screen.getByText("slo_breach · 219 s")).toBeInTheDocument();
      expect(screen.queryByText("Incidents could not be loaded")).toBeNull();
    });

    it("shows the empty state with Retry when the first load fails", async () => {
      mockFetch([{ path: "/api/incidents/", status: 500, body: { detail: "db down" } }]);
      renderWithClient(<IncidentsPage />, { initialEntries: ["/incidents"] });
      expect(await screen.findByText("Incidents could not be loaded")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    });

    it("marks the page fresh under /incidents after a successful load", async () => {
      mockFetch([{ path: "/api/incidents/", body: page([incident()]) }]);
      mount(makeClient());
      await screen.findByText("slo_breach · 219 s");
      await waitFor(() => expect(screen.getByTestId("fresh")).toHaveTextContent("/incidents"));
    });
  });
});
