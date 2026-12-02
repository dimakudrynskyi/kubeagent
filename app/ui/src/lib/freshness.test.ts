import { expect, it } from "vitest";
import { act, renderHook } from "@testing-library/react";
import { markFixture, markFresh, useFreshness } from "./freshness";

it("tracks the last successful fetch (key + query timestamp) and the fixture flag", () => {
  const { result } = renderHook(() => useFreshness());
  expect(result.current.last).toBeNull();
  act(() => markFresh("/", 1234));
  expect(result.current.last).toEqual({ key: "/", at: 1234 });
  act(() => markFresh("/incidents", 5678));
  expect(result.current.last).toEqual({ key: "/incidents", at: 5678 });
  act(() => markFixture(true));
  expect(result.current.fixture).toBe(true);
});
