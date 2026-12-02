import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { Approval } from "../api";
import { mockFetch, renderWithClient } from "../test/utils";
import { ApprovalsPage } from "./Approvals";

afterEach(() => vi.unstubAllGlobals());

const pending: Approval = {
  id: 7,
  run_id: "20261020T120000Z-cpu_stress-cartservice-full-01",
  decision_seq: 1,
  decision: { target: "cartservice", fault_hypothesis: "cpu_saturation", action: "scale_up", params: { delta: 1 }, evidence: ["#1 cpu high"], confidence: 0.8, abstain: false },
  policy_check: { seq: 1, decision_target: "cartservice", action: "scale_up", passed: true, failed_rules: [], variant: "default", evidence_sources: ["metrics", "traces"], detail: "" },
  requested_at: new Date().toISOString(),
  expires_at: new Date(Date.now() + 600_000).toISOString(),
  status: "pending",
  decided_by: "",
  decided_at: null,
  reason: "",
};

test("approve posts the reason to the approval endpoint", async () => {
  const fetch = mockFetch([
    { path: /\/api\/control\/approvals\?status=pending$/, body: [pending] },
    { path: /\/api\/control\/approvals\?status=deciding$/, body: [] },
    { path: /\/api\/control\/approvals\?$/, body: [pending] },
    { method: "POST", path: "/api/control/approvals/7/approve", body: { ...pending, status: "approved" } },
  ]);
  renderWithClient(<ApprovalsPage />);
  const card = await screen.findByRole("article", { name: "approval 7" });
  expect(within(card).getByText(/expires in 9:5\d|expires in 10:00/)).toBeInTheDocument();
  expect(within(card).getByText("admitted")).toBeInTheDocument();
  fireEvent.change(within(card).getByRole("textbox"), { target: { value: "looks right" } });
  fireEvent.click(within(card).getByRole("button", { name: "Approve" }));
  await waitFor(() =>
    expect(fetch).toHaveBeenCalledWith("/api/control/approvals/7/approve", expect.objectContaining({ method: "POST", body: JSON.stringify({ reason: "looks right" }) })),
  );
});

test("reject calls the reject endpoint; a 409 is reported", async () => {
  const fetch = mockFetch([
    { path: /\/api\/control\/approvals\?status=pending$/, body: [pending] },
    { path: /\/api\/control\/approvals\?status=deciding$/, body: [] },
    { path: /\/api\/control\/approvals\?$/, body: [] },
    { method: "POST", path: "/api/control/approvals/7/reject", status: 409, body: { detail: "approval is expired" } },
  ]);
  renderWithClient(<ApprovalsPage />);
  const card = await screen.findByRole("article", { name: "approval 7" });
  fireEvent.click(within(card).getByRole("button", { name: "Reject" }));
  await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/control/approvals/7/reject", expect.objectContaining({ method: "POST" })));
  expect(await screen.findByText(/Not pending any more.*approval is expired/)).toBeInTheDocument();
});

test("expired and deciding approvals cannot be decided", async () => {
  mockFetch([
    { path: /\/api\/control\/approvals\?status=pending$/, body: [{ ...pending, expires_at: new Date(Date.now() - 1000).toISOString() }] },
    { path: /\/api\/control\/approvals\?status=deciding$/, body: [{ ...pending, id: 8, status: "deciding" }] },
    { path: /\/api\/control\/approvals\?$/, body: [] },
  ]);
  renderWithClient(<ApprovalsPage />);
  const card = await screen.findByRole("article", { name: "approval 7" });
  expect(within(card).getByRole("button", { name: "Approve" })).toBeDisabled();
  const claimed = screen.getByRole("article", { name: "approval 8" });
  expect(within(claimed).getByRole("button", { name: "Reject" })).toBeDisabled();
  expect(within(claimed).getByText("deciding")).toBeInTheDocument();
});
