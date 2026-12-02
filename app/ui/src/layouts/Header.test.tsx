import { act, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { subscribe } from "../events";
import { Header } from "./Header";
import { markFresh } from "../lib/freshness";
import { FakeWebSocket } from "../test/setup";
import { mockFetch, renderWithClient } from "../test/utils";

const T0 = new Date("2026-10-12T10:00:00Z").getTime();

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(T0);
  mockFetch([]);
});
afterEach(() => vi.useRealTimers());

const renderHeader = (path: string) => renderWithClient(<Header username="v" staff={false} onOpenMobile={() => {}} />, { me: { username: "v", is_staff: false }, initialEntries: [path] });

// Tests share the module-level freshness store, so the "nothing reported yet" case must stay first.
it("renders no age before any page reported a fetch", () => {
  renderHeader("/");
  expect(screen.queryByRole("status")).toBeNull();
});

it("shows live, then stale (socket open), then offline (socket closed) as the last fetch ages", () => {
  renderHeader("/");
  const unsubscribe = subscribe(() => {});
  act(() => FakeWebSocket.instances[0].onopen?.());
  act(() => markFresh("/", Date.now()));
  expect(screen.getByRole("status")).toHaveTextContent(/^Live \(\d+s\)$/);
  act(() => void vi.advanceTimersByTime(31_000));
  expect(screen.getByRole("status")).toHaveTextContent(/^Stale \(\d+s\)$/);
  act(() => unsubscribe()); // closes the socket
  expect(screen.getByRole("status")).toHaveTextContent(/^Offline$/);
});

it("uses the query timestamp, so old cached data shows its true age", () => {
  renderHeader("/");
  act(() => markFresh("/", T0 - 45_000));
  expect(screen.getByRole("status")).toHaveTextContent("Offline"); // stale and the default FakeWebSocket is closed
});

it("shows nothing when the fetch was reported by another route", () => {
  renderHeader("/audit");
  act(() => markFresh("/", Date.now()));
  expect(screen.queryByRole("status")).toBeNull();
});

it("maps a detail route to its root", () => {
  renderHeader("/incidents/run-1");
  act(() => markFresh("/incidents", Date.now()));
  expect(screen.getByRole("status")).toHaveTextContent(/^Live/);
});

it("hides the runner badge, socket dot and kill switch below the md breakpoint (staff)", async () => {
  mockFetch([{ path: "/api/control/runner-status", body: { active_run: null, active_stage: null } }]); // kill switch -> 404 -> "unavailable"
  renderWithClient(<Header username="v" staff onOpenMobile={() => {}} />, { me: { username: "v", is_staff: true }, initialEntries: ["/"] });
  await act(async () => void (await vi.advanceTimersByTimeAsync(50)));
  for (const text of ["runner idle", "live", "kill switch: unavailable"]) {
    const wrapper = screen.getByText(text).closest("span.hidden");
    expect(wrapper, text).not.toBeNull();
    expect(wrapper).toHaveClass("hidden", "md:flex");
  }
});
