import { fireEvent, render, screen } from "@testing-library/react";
import { useSearchParams } from "react-router-dom";
import { describe, expect, it } from "vitest";
import type { Issue } from "../../lib/clusterIssues";
import { renderWithClient } from "../../test/utils";
import { CapacityBar } from "./capacity-bar";
import { Freshness } from "./freshness";
import { IssueList } from "./issue-list";
import { RingStat } from "./ring-stat";
import { SectionTabs } from "./section-tabs";
import { SeverityPill } from "./severity-pill";
import { StageStepper } from "./stage-stepper";

const fmt = (n: number | null) => (n === null ? "—" : `${n} m`);

describe("RingStat", () => {
  it("labels a ring with value, total and percentage", () => {
    render(<RingStat label="Pods running" value={4} total={4} />);
    expect(screen.getByRole("img", { name: "Pods running 4 of 4 (100 %)" })).toBeInTheDocument();
  });
  it("does not round 399 of 400 up to 100 %", () => {
    render(<RingStat label="Pods running" value={399} total={400} />);
    expect(screen.getByRole("img", { name: "Pods running 399 of 400 (99 %)" })).toBeInTheDocument();
  });
  it("folds the hint into the accessible name", () => {
    render(<RingStat label="Pods running" value={3} total={4} hint="1 pending" />);
    expect(screen.getByRole("img", { name: "Pods running 3 of 4 (75 %) — 1 pending" })).toBeInTheDocument();
  });
  it("has no ring without total", () => {
    render(<RingStat label="Restarts" value={3} hint="last hour" />);
    expect(screen.getByRole("img", { name: "Restarts 3 — last hour" })).toBeInTheDocument();
    expect(document.querySelector("svg")).toBeNull();
  });
});

describe("CapacityBar", () => {
  it("shows usage as a meter and percent of allocatable", () => {
    render(<CapacityBar title="CPU" used={2120} requested={1500} limited={4000} allocatable={7850} format={fmt} />);
    const meter = screen.getByRole("meter", { name: /CPU/ });
    expect(meter).toHaveAttribute("aria-valuenow", "27");
    expect(meter).toHaveAttribute("aria-valuemin", "0");
    expect(meter).toHaveAttribute("aria-valuemax", "100");
    expect(screen.getByText("27 % of allocatable")).toBeInTheDocument();
    expect(screen.getByText("In use")).toBeInTheDocument();
    expect(screen.getByText("Reserved by requests")).toBeInTheDocument();
    for (const l of ["Requested", "Limited", "Allocatable", "Usage"]) expect(screen.getByText(l)).toBeInTheDocument();
  });
  it("renders dashes when values are unknown", () => {
    render(<CapacityBar title="Memory" used={null} requested={null} limited={null} allocatable={null} format={fmt} />);
    expect(screen.getAllByText("—").length).toBeGreaterThanOrEqual(4);
    expect(screen.getByRole("meter")).not.toHaveAttribute("aria-valuenow", "NaN");
  });
});

describe("SeverityPill", () => {
  it("renders the severity as text", () => {
    render(<SeverityPill severity="critical" />);
    expect(screen.getByText("critical")).toBeInTheDocument();
  });
});

describe("Freshness", () => {
  it("is Fresh for a current timestamp", () => {
    render(<Freshness t={new Date().toISOString()} />);
    expect(screen.getByRole("status")).toHaveTextContent("Fresh");
  });
  it("is Stale after the threshold", () => {
    render(<Freshness t={new Date(Date.now() - 60_000).toISOString()} />);
    expect(screen.getByRole("status")).toHaveTextContent("Stale");
  });
  it("is Unavailable when flagged or without a timestamp", () => {
    const { rerender } = render(<Freshness t={new Date().toISOString()} unavailable />);
    expect(screen.getByRole("status")).toHaveTextContent("Unavailable");
    rerender(<Freshness t={null} />);
    expect(screen.getByRole("status")).toHaveTextContent("Unavailable");
  });
});

describe("SectionTabs", () => {
  it("keeps the active tab in the URL and renders its content", () => {
    const Probe = () => <span data-testid="q">{useSearchParams()[0].toString()}</span>;
    renderWithClient(
      <>
        <SectionTabs
          tabs={[
            { id: "overview", label: "Overview" },
            { id: "issues", label: "Issues", count: 4 },
          ]}
          defaultTab="overview"
        >
          {(active) => <div data-testid="body">{active}</div>}
        </SectionTabs>
        <Probe />
      </>,
    );
    expect(screen.getByTestId("body")).toHaveTextContent("overview");
    fireEvent.mouseDown(screen.getByRole("tab", { name: /Issues/ }), { button: 0 });
    expect(screen.getByTestId("q")).toHaveTextContent("tab=issues");
    expect(screen.getByTestId("body")).toHaveTextContent("issues");
  });
  it("opens the tab named in the URL", () => {
    renderWithClient(
      <SectionTabs tabs={[{ id: "a", label: "A" }, { id: "b", label: "B" }]} defaultTab="a">
        {(active) => <div data-testid="body">{active}</div>}
      </SectionTabs>,
      { initialEntries: ["/x?tab=b"] },
    );
    expect(screen.getByTestId("body")).toHaveTextContent("b");
  });
});

const mk = (n: number, severity: Issue["severity"]): Issue => ({
  id: `i${n}`,
  severity,
  kind: "Pod",
  namespace: "boutique",
  name: `pod-${n}`,
  title: `Pod boutique/pod-${n}`,
  detail: `detail ${n}`,
  count: 1,
  link: `/cluster?tab=resources&kind=pods&q=pod-${n}`,
});

describe("IssueList", () => {
  it("truncates to the limit with an N more link and shows the legend", () => {
    renderWithClient(<IssueList issues={[mk(1, "critical"), mk(2, "warning"), mk(3, "warning")]} limit={2} />);
    expect(screen.getByText("1 more")).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: /Pod boutique/ })).toHaveLength(2);
    expect(screen.getByText("critical 1 · warning 2 · info 0")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Pod boutique\/pod-1/ })).toHaveAttribute("href", "/cluster?tab=resources&kind=pods&q=pod-1");
  });
  it("shows no more link when everything fits", () => {
    renderWithClient(<IssueList issues={[mk(1, "info")]} limit={5} showBar={false} />);
    expect(screen.queryByText(/more$/)).toBeNull();
  });
});

describe("StageStepper", () => {
  it("marks only the current step", () => {
    render(<StageStepper stages={["detected", "ranked", "acted"]} current="ranked" />);
    const items = screen.getAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(items[1]).toHaveAttribute("aria-current", "step");
    expect(items[0]).not.toHaveAttribute("aria-current");
    expect(items[2]).not.toHaveAttribute("aria-current");
  });
  it("shows state by shape, not colour alone", () => {
    render(<StageStepper stages={["a", "b", "c"]} current="b" />);
    expect(screen.getByTestId("step-done").querySelector("svg")).not.toBeNull();
    expect(screen.getByTestId("step-current")).toBeInTheDocument();
    expect(screen.getByTestId("step-future")).toBeInTheDocument();
  });
  it("shows a visible failed marker on the current step", () => {
    render(<StageStepper stages={["a", "b", "c"]} current="b" failed />);
    expect(screen.getByText("failed")).toBeVisible();
    expect(screen.getByTestId("step-failed").querySelector("svg")).not.toBeNull();
  });
  it("uses custom labels", () => {
    render(<StageStepper stages={["a", "b"]} current={null} labels={(s) => s.toUpperCase()} />);
    expect(screen.getByText("A")).toBeInTheDocument();
  });
});
