import { Link } from "react-router-dom";
import { type Issue, issueCounts, type Severity } from "../../lib/clusterIssues";
import { SeverityPill } from "./severity-pill";

const ORDER: Severity[] = ["critical", "warning", "info"];
const SEGMENT: Record<Severity, string> = { critical: "bg-destructive", warning: "bg-warning", info: "bg-info" };

function SeverityBar({ issues }: { issues: Issue[] }) {
  const counts = issueCounts(issues);
  return (
    <div className="flex flex-col gap-1.5">
      <div className="flex h-1.5 gap-0.5 overflow-hidden rounded-full bg-muted">
        {ORDER.filter((s) => counts[s] > 0).map((s) => (
          <div key={s} title={`${s}: ${counts[s]}`} className={SEGMENT[s]} style={{ width: `${(counts[s] / issues.length) * 100}%` }} />
        ))}
      </div>
      <p className="text-xs tabular-nums text-muted-foreground">{ORDER.map((s) => `${s} ${counts[s]}`).join(" · ")}</p>
    </div>
  );
}

/** "What is wrong now": severity bar plus the top issues, each a deep link into the cluster resources. */
export function IssueList({ issues, limit = 5, showBar = true, moreHref = "/cluster?tab=issues" }: { issues: Issue[]; limit?: number; showBar?: boolean; moreHref?: string }) {
  if (issues.length === 0) return <p className="text-sm text-muted-foreground">No issues</p>;
  const shown = issues.slice(0, limit);
  const hidden = issues.length - shown.length;
  return (
    <div className="flex flex-col gap-3">
      {showBar && <SeverityBar issues={issues} />}
      <ul className="flex flex-col divide-y divide-border">
        {shown.map((i) => (
          <li key={i.id}>
            <Link to={i.link} className="flex items-center gap-3 rounded-md px-1 py-2 transition-colors hover:bg-muted focus-visible:ring-[3px] focus-visible:ring-ring/30 focus-visible:outline-none">
              <SeverityPill severity={i.severity} />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-sm font-medium text-foreground">{i.title}</span>
                <span className="block truncate text-xs text-muted-foreground">{i.detail}</span>
              </span>
            </Link>
          </li>
        ))}
      </ul>
      {hidden > 0 && (
        <Link to={moreHref} className="text-sm font-medium text-primary hover:underline">
          {hidden} more
        </Link>
      )}
    </div>
  );
}
