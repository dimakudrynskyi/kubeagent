import { useId } from "react";
import { SearchX } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import type { ClusterSnapshot } from "../../api";
import { Button } from "../../components/ui/button";
import { Card, CardContent } from "../../components/ui/card";
import { EmptyState } from "../../components/ui/empty-state";
import { FilterBar } from "../../components/ui/filter-bar";
import { IssueList } from "../../components/ui/issue-list";
import { Select } from "../../components/ui/select";
import type { Issue, Severity } from "../../lib/clusterIssues";

const SEVERITIES: Severity[] = ["critical", "warning", "info"];
const KINDS: Issue["kind"][] = ["Node", "Pod", "Deployment", "Chaos", "Event"];
const FILTERS = ["severity", "kind", "ns"] as const;

/** Every derived issue, filtered by severity / kind / namespace from the URL (`?severity=&kind=&ns=`). */
export function IssuesTab({ s, issues }: { s: ClusterSnapshot; issues: Issue[] }) {
  const [params, setParams] = useSearchParams();
  const titleId = useId();
  // `kind` and `ns` are shared with the Resources tab; values this tab does not know mean "all".
  const severity = SEVERITIES.find((v) => v === params.get("severity")) ?? "";
  const kind = KINDS.find((v) => v === params.get("kind")) ?? "";
  const ns = s.namespaces.find((v) => v === params.get("ns")) ?? "";
  const shown = issues.filter((i) => (!severity || i.severity === severity) && (!kind || i.kind === kind) && (!ns || i.namespace === ns));
  const filtered = Boolean(severity || kind || ns);

  const set = (key: (typeof FILTERS)[number], value: string) =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        if (value) next.set(key, value);
        else next.delete(key);
        return next;
      },
      { replace: true },
    );
  const reset = () =>
    setParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        FILTERS.forEach((f) => next.delete(f));
        return next;
      },
      { replace: true },
    );

  return (
    <div className="flex flex-col gap-4">
      <FilterBar onReset={reset} canReset={filtered}>
        <Select aria-label="severity" wrapperClassName="w-full sm:w-40" value={severity} onChange={(e) => set("severity", e.target.value)}>
          <option value="">All severities</option>
          {SEVERITIES.map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </Select>
        <Select aria-label="kind" wrapperClassName="w-full sm:w-40" value={kind} onChange={(e) => set("kind", e.target.value)}>
          <option value="">All kinds</option>
          {KINDS.map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </Select>
        <Select aria-label="namespace" wrapperClassName="w-full sm:w-44" value={ns} onChange={(e) => set("ns", e.target.value)}>
          <option value="">All namespaces</option>
          {s.namespaces.map((v) => (
            <option key={v} value={v}>
              {v}
            </option>
          ))}
        </Select>
      </FilterBar>
      <Card role="region" aria-labelledby={titleId}>
        <CardContent className="pt-4">
          <h2 id={titleId} className="sr-only">
            Issue list
          </h2>
          {shown.length === 0 && filtered ? (
            <EmptyState
              compact
              icon={SearchX}
              title="No issues match these filters"
              description={`${issues.length} issue(s) in total.`}
              action={
                <Button variant="outline" size="sm" onClick={reset}>
                  Reset filters
                </Button>
              }
            />
          ) : (
            <IssueList issues={shown} limit={Math.max(1, shown.length)} showBar />
          )}
        </CardContent>
      </Card>
    </div>
  );
}
