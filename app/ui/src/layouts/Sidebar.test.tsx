import { screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { Sidebar } from "./Sidebar";
import { mockFetch, renderWithClient } from "../test/utils";

const props = { collapsed: false, onToggleCollapsed: () => {}, mobileOpen: false, onCloseMobile: () => {} };
const GROUPS = ["Respond", "Agent", "Cluster", "Manage"];

it("renders groups and hides staff-only items for non-staff", () => {
  mockFetch([{ path: "/api/control/approvals", body: [] }]);
  renderWithClient(<Sidebar staff={false} {...props} />, { me: { username: "v", is_staff: false } });
  // "Cluster" is both a group label and its single item, hence getAllByText.
  for (const g of GROUPS) expect(screen.getAllByText(g).length).toBeGreaterThan(0);
  expect(screen.getByRole("link", { name: /now/i })).toHaveAttribute("href", "/now");
  expect(screen.getByRole("link", { name: /cluster/i })).toHaveAttribute("href", "/cluster");
  for (const name of [/approvals/i, /audit/i, /chaos/i]) expect(screen.queryByRole("link", { name })).toBeNull();
});

it("shows the staff-only items to staff", () => {
  mockFetch([{ path: "/api/control/approvals", body: [] }]);
  renderWithClient(<Sidebar staff {...props} />);
  expect(screen.getByRole("link", { name: /approvals/i })).toHaveAttribute("href", "/approvals");
  expect(screen.getByRole("link", { name: /audit/i })).toHaveAttribute("href", "/audit");
  expect(screen.getByRole("link", { name: /chaos/i })).toHaveAttribute("href", "/chaos");
});

it("orders the group labels Respond, Agent, Cluster, Manage", () => {
  mockFetch([{ path: "/api/control/approvals", body: [] }]);
  const { container } = renderWithClient(<Sidebar staff {...props} />);
  const labels = [...container.querySelectorAll("nav > div > div:first-child")].map((e) => e.textContent);
  expect(labels).toEqual(GROUPS);
});
