import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { injectRules } from "../lib/inject";
import { FakeWebSocket } from "../test/setup";
import { mockFetch, renderWithClient } from "../test/utils";
import { ChaosPage } from "./Chaos";

afterEach(() => vi.unstubAllGlobals());

const RUN = "20261020T120000Z-cpu_stress-cartservice-full-01";
const base = [
  { path: "/api/control/scenarios", body: [{ id: "cpu_stress-cartservice", fault_type: "cpu_stress", target: "cartservice", params: {} }, { id: "bad_deploy-frontend", fault_type: "bad_deploy", target: "frontend", params: {} }] },
  { path: "/api/configs/llm", body: [{ kind: "llm", version: 1, is_active: true, data: { providers: { claude: {}, fake: {} }, caps: { incident_usd: 0.25, daily_usd: 5 } }, comment: "", created_at: "", created_by: null }] },
  { path: "/api/control/runner-status", body: { active: null } },
  { path: "/api/control/budget", body: { spent_today_usd: 0.1 } },
];

test("inject rules follow the backend", () => {
  expect(injectRules("a")).toMatchObject({ llm: false, modes: ["auto"] });
  expect(injectRules("g")).toMatchObject({ llm: false, modes: ["auto"] });
  expect(injectRules("v")).toMatchObject({ llm: true, modes: ["dry-run"] });
  expect(injectRules("full").modes).toHaveLength(3);
});

test("form forces LLM none + auto for g, posts the run, and shows live stages with the record link", async () => {
  const fetch = mockFetch([
    ...base,
    { method: "POST", path: "/api/control/inject", body: { run_id: RUN } },
    { path: `/api/incidents/${RUN}/`, status: 404, body: { detail: "not found" } },
  ]);
  renderWithClient(<ChaosPage />);
  await screen.findByRole("option", { name: "cpu_stress-cartservice" });
  await screen.findByRole("option", { name: "claude" });
  fireEvent.change(screen.getByRole("combobox", { name: "scenario" }), { target: { value: "cpu_stress-cartservice" } });
  const selects = screen.getAllByRole("combobox");
  fireEvent.change(selects[1], { target: { value: "g" } });
  expect(selects[2]).toBeDisabled(); // LLM
  expect(selects[3]).toBeDisabled(); // mode
  expect((selects[3] as HTMLSelectElement).value).toBe("auto");
  fireEvent.click(screen.getByRole("button", { name: "Inject…" }));
  fireEvent.click(screen.getByRole("button", { name: "Inject" }));
  await waitFor(() =>
    expect(fetch).toHaveBeenCalledWith(
      "/api/control/inject",
      expect.objectContaining({ body: JSON.stringify({ scenario_id: "cpu_stress-cartservice", configuration: "g", llm: null, mode: "auto" }) }),
    ),
  );
  expect(await screen.findByText(`Waiting for stage events of ${RUN}…`)).toBeInTheDocument();

  act(() => FakeWebSocket.emit({ kind: "incident.stage", run_id: RUN, stage: "injected", detail: {}, source: "runner", t: "2026-10-20T12:00:03Z" }));
  expect(await screen.findByText("Fault injected")).toBeInTheDocument();
  expect(screen.getByText("12:00:03")).toBeInTheDocument();

  mockFetch([...base, { path: `/api/incidents/${RUN}/`, body: { run_id: RUN, record: {} } }]);
  act(() => FakeWebSocket.emit({ kind: "incident.stage", run_id: RUN, stage: "record_written", detail: {}, source: "runner", t: "2026-10-20T12:09:00Z" }));
  expect(await screen.findByRole("link", { name: "Open the record" })).toBeInTheDocument();
});

test("free-text scenario fallback when the catalogue is unavailable", async () => {
  mockFetch([{ path: "/api/control/scenarios", status: 503, body: { detail: "scenarios.yaml unreadable" } }, ...base.slice(1)]);
  renderWithClient(<ChaosPage />);
  expect(await screen.findByRole("textbox", { name: "scenario id" })).toBeInTheDocument();
  expect(screen.getByText(/scenarios.yaml unreadable/)).toBeInTheDocument();
});
