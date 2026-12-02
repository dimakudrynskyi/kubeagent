import { act, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { FakeWebSocket } from "../test/setup";
import { mockFetch, renderWithClient } from "../test/utils";
import { KillSwitchBanner, KillSwitchToggle } from "./KillSwitch";

afterEach(() => vi.unstubAllGlobals());

const on = { enabled: true, reason: "chaos drill", changed_at: "2026-10-20T12:00:00Z", changed_by: "dmytro", env_override: false };
const off = { enabled: false, reason: "", changed_at: null, changed_by: null, env_override: false };

test("banner shows when the kill switch is enabled, with reason and who", async () => {
  mockFetch([{ path: "/api/control/kill-switch", body: on }]);
  renderWithClient(<KillSwitchBanner />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Kill switch is ON");
  expect(screen.getByRole("alert")).toHaveTextContent("chaos drill");
  expect(screen.getByRole("alert")).toHaveTextContent("by dmytro");
});

test("banner hidden when disabled, appears on a live kill_switch.changed event", async () => {
  const fetch = mockFetch([{ path: "/api/control/kill-switch", body: off }]);
  renderWithClient(<KillSwitchBanner />);
  await waitFor(() => expect(fetch).toHaveBeenCalled());
  expect(screen.queryByRole("alert")).toBeNull();
  act(() => FakeWebSocket.emit({ kind: "kill_switch.changed", kill_switch: on }));
  expect(await screen.findByRole("alert")).toHaveTextContent("chaos drill");
});

test("toggle requires a reason and posts it", async () => {
  const fetch = mockFetch([
    { path: "/api/control/kill-switch", body: off },
    { method: "POST", path: "/api/control/kill-switch", body: on },
  ]);
  renderWithClient(<KillSwitchToggle />);
  const { fireEvent } = await import("@testing-library/react");
  fireEvent.click(await screen.findByRole("button", { name: /kill switch: off/ }));
  const enable = screen.getByRole("button", { name: "Enable" });
  expect(enable).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "drill" } });
  fireEvent.click(enable);
  await waitFor(() => expect(fetch).toHaveBeenCalledWith("/api/control/kill-switch", expect.objectContaining({ method: "POST", body: JSON.stringify({ enabled: true, reason: "drill" }) })));
  expect(await screen.findByRole("button", { name: /kill switch: ON/ })).toBeInTheDocument();
});
