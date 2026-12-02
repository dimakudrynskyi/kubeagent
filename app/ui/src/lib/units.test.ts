import { describe, expect, it } from "vitest";
import { age, cores, gib, pctOf } from "./units";

describe("units", () => {
  it("formats cores", () => {
    expect(cores(2120)).toBe("2.12 cores");
    expect(cores(850)).toBe("850 mCPU");
    expect(cores(null)).toBe("—");
  });
  it("formats memory", () => {
    expect(gib(2 * 2 ** 30 - 128 * 2 ** 20)).toBe("1.88 GiB");
    expect(gib(768 * 2 ** 20)).toBe("768 MiB");
    expect(gib(undefined)).toBe("—");
  });
  it("formats age", () => {
    expect(age(30)).toBe("30 s");
    expect(age(750)).toBe("12 m");
    expect(age(3 * 3600 + 10)).toBe("3 h");
    expect(age(2 * 86400 + 5)).toBe("2 d");
    expect(age(null)).toBe("—");
  });
  it("pctOf guards zero and null", () => {
    expect(pctOf(27, 100)).toBe(27);
    expect(pctOf(1, 0)).toBeNull();
    expect(pctOf(null, 10)).toBeNull();
  });
});
