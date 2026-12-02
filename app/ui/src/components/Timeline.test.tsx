import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { Timeline } from "./Timeline";

const record = {
  baseline: { t_from: "2026-10-04T09:48:36Z", t_to: "2026-10-04T09:53:36Z", p99_ms: { frontend: 24.3 } },
  ground_truth: { t_inject: "2026-10-04T09:53:39Z", chaos_object: "StressChaos/rc-x" },
  detection: { t_detect: "2026-10-04T09:54:24Z", t_change_estimate: "2026-10-04T09:53:54Z", trigger: "bocpd_and_slo", bocpd_index: 58 },
  fault_events: [{ t: "2026-10-04T09:56:00Z", kind: "reinjected", chaos_object: "StressChaos/rc-x-r1" }],
  actions: [],
  cleanup: { t_start: "2026-10-04T09:58:00Z", healthy_after_s: 40.2, notes: [] },
};

test("timeline shows relative times and trigger", () => {
  render(<Timeline record={record} />);
  expect(screen.getByText("+45 s")).toBeInTheDocument();
  expect(screen.getByText(/bocpd_and_slo/)).toBeInTheDocument();
  expect(screen.getByText("StressChaos/rc-x-r1")).toBeInTheDocument();
  expect(screen.getByText(/healthy after 40 s/)).toBeInTheDocument();
});
