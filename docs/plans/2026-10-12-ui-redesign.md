# UI Redesign, Cluster Monitoring and Live Incidents — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Every task ends with `make check` (Python) and/or `make ui-check` (UI) green. **No commits**: commits happen only on Dmytro's explicit instruction (`~/.claude/rules/git.md`); each task's final step is "report done" instead of "commit".

**Goal:** Dark-first, dense control-plane UI with a grouped sidebar; a read-only Cluster section (health, capacity, issues, resources) served from the `viewer` ServiceAccount or a synthetic fixture; a Now page with live runs persisted from stage events; a redesigned incident archive.

**Architecture:** Re-skin, not rewrite. `app/ui/src/theme/tokens.css` gets new values under the same token names so every existing component keeps working; new primitives live in `app/ui/src/components/ui/`; issue derivation is a pure TypeScript function tested with vitest. Django gains `apps/cluster/snapshot.py` (collectors + fixture source), `LiveRun` in `apps/control` (upserted by the existing `events_view`) and `GET /api/control/live`. Nothing in `brain`, `runner`, `actuator`, RBAC or `configs/` changes.

**Tech Stack:** React 19, Vite 8, TypeScript 6, Tailwind 4 (`@theme inline`), Radix UI, TanStack Query 5, React Router 7, lucide-react, vitest 5 + Testing Library; Django 5 + DRF + Channels, `kubernetes` client, pytest; uv workspace; `make check`, `make ui-check`.

**Spec:** `docs/superpowers/specs/2026-10-12-ui-redesign-cluster-now-design.md`

## Global Constraints

- Token names in `tokens.css` and the `@theme inline` block of `globals.css` stay unchanged; only values change (spec §2.1).
- Dark is the default when nothing is stored: `storedTheme() ?? "dark"` and the same rule in `index.html` (spec §2.1).
- Every text/background pair ≥ 4.5:1; status is never conveyed by colour alone (text in every pill, numbers in every ring/bar aria-label) (spec §2.1, §2.3).
- Units from the API are base units: millicores (`cpu_m`), bytes (`mem_b`), seconds (`age_s`); the UI formats (spec §3.1).
- `/api/cluster/snapshot` never returns 500 because one collector failed: a failed collector adds `{source, error}` to `errors` and leaves its list empty (spec §3.1).
- Fixture files carry `"source": "fixture"` and a `note` saying they are synthetic; they live under `app/web/fixtures/`, never under `results/` (spec §3.4).
- Fixture mode is always visible in the Header (`Fixture data` badge) (spec §5).
- Stale rule for live runs: `active` and `t_updated` older than 40 min → reported `stale`, not persisted (spec §4.1).
- Out of scope: Helm / GitOps / Traffic / Timeline tabs, Chat, Logs, writes, RBAC changes (spec §3.3).
- Code, comments, file names and docs under `docs/plans` in English; `docs/STATUS.md`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md` in Ukrainian (CLAUDE.md).
- No commits without Dmytro's instruction; no `Co-Authored-By`.

## Review Focus

Inputs the spec implies but does not spell out; each has a pinned test in the owning task:

1. A pod with **no `limits` and no `usage`** (metrics-server down, BestEffort pod) must render `—` in usage cells and must not produce a "usage > 90 %" issue or a division by zero — Task 5 (`deriveIssues`), Task 7 (Resources table).
2. A **Deployment scaled to 0** (`desired == 0`) is healthy, not critical ("ready == 0 && desired > 0" only) — Task 5.
3. A stage event that arrives **out of order** (brain `done` after runner `cleanup`, or a duplicate `ranked`) must not downgrade a `done` run back to `active` and must not duplicate stages — Task 8.
4. A `record_written` event whose **import fails** still marks the `LiveRun` `done` (the run is finished on the stand) and keeps `incident = None` — Task 8.
5. `/api/cluster/snapshot` with the viewer kubeconfig **file missing** (laptop without `infra/kubeconfigs/`) must answer 200 with every collector in `errors`, not 500 — Task 3.

---

## File structure

| Path | Responsibility |
|---|---|
| `app/ui/src/theme/tokens.css` | token values (dark base + light), unchanged names |
| `app/ui/src/theme/theme.ts`, `app/ui/index.html` | dark default |
| `app/ui/src/layouts/nav.ts` | `NAV_GROUPS` + flat `NAV`, `routeMeta` incl. `/now`, `/cluster` |
| `app/ui/src/layouts/Sidebar.tsx` | grouped rendering |
| `app/ui/src/layouts/Header.tsx` | `Live (Ns)` freshness, runner/mode badge, fixture badge |
| `app/ui/src/lib/freshness.ts` | module-level "last successful fetch" store + `useFreshness()` |
| `app/ui/src/components/ui/ring-stat.tsx`, `capacity-bar.tsx`, `section-tabs.tsx`, `severity-pill.tsx`, `freshness.tsx`, `issue-list.tsx`, `stage-stepper.tsx` | new primitives, one file each |
| `app/ui/src/lib/units.ts` | `cores(m)`, `gib(b)`, `age(s)`, `pctOf(a, b)` |
| `app/ui/src/lib/clusterIssues.ts` | `deriveIssues(snapshot)`, `clusterHealth(issues, errors)` |
| `app/ui/src/pages/Cluster.tsx` + `pages/cluster/{OverviewTab,IssuesTab,TopologyTab,ResourcesTab}.tsx` | Cluster page and tabs |
| `app/ui/src/pages/Now.tsx` | live page |
| `app/ui/src/pages/Incidents.tsx` | archive redesign |
| `app/ui/src/api.ts` | `ClusterSnapshot`, `LiveState`, `LiveRun` types; `api.snapshot`, `api.live` |
| `app/web/apps/cluster/snapshot.py` | collectors (`collect_nodes`, `collect_pods`, …), `build_snapshot()`, `load_fixture(name)` |
| `app/web/apps/cluster/views.py` | `snapshot_view`; `overview_view` honours fixture mode |
| `app/web/fixtures/cluster_snapshot.json`, `cluster_overview.json` | synthetic data |
| `app/web/scripts/make_cluster_fixture.py` | fixture generator |
| `app/web/apps/control/models.py`, `migrations/0004_liverun.py` | `LiveRun` |
| `app/web/apps/control/live.py` | `record_stage(run_id, stage, detail, source, t)`, `live_state()` |
| `app/web/apps/control/views.py`, `urls.py` | upsert in `events_view`, `live_view` |
| `app/web/tests/test_cluster.py`, `test_live.py` | Django tests |
| `FRONTEND_STYLE_GUIDE.md`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md`, `docs/STATUS.md` | docs |

Commands (run from `app/`): Python `make check` (= `uv run ruff check . && uv run ruff format --check .`, `CHANNEL_LAYER=memory uv run mypy`, `CHANNEL_LAYER=memory uv run pytest`); one test file: `cd web && CHANNEL_LAYER=memory uv run pytest tests/test_cluster.py -v`. UI: `make ui-check`; one test: `cd ui && npx vitest run src/lib/clusterIssues.test.ts`.

---

### Task 1: Tokens, dark default, units helper

**Files:**
- Modify: `app/ui/src/theme/tokens.css` (values in `:root` and `[data-theme="dark"]`)
- Modify: `app/ui/src/theme/theme.ts:24` (`let current`)
- Modify: `app/ui/index.html:8-16` (pre-paint script)
- Create: `app/ui/src/lib/units.ts`, `app/ui/src/lib/units.test.ts`

**Interfaces:**
- Produces: `cores(m: number | null | undefined): string` ("2.12 cores", "850 mCPU" below 1000 m, "—" for null); `gib(b: number | null | undefined): string` ("1.88 GiB", "768 MiB" below 1 GiB, "—"); `age(s: number | null | undefined): string` ("30 s", "12 m", "3 h", "2 d", "—"); `pctOf(part: number | null | undefined, whole: number | null | undefined): number | null` (null when whole is 0/null).

- [ ] **Step 1: Write the failing units tests**

`app/ui/src/lib/units.test.ts`:
```ts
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
```

- [ ] **Step 2: Run, expect failure**

Run: `cd app/ui && npx vitest run src/lib/units.test.ts`
Expected: FAIL — cannot resolve `./units`.

- [ ] **Step 3: Implement `units.ts`**

```ts
/** Formatting of the base units of /api/cluster/snapshot: millicores, bytes, seconds. "—" for unknown. */
const DASH = "—";

export const cores = (m?: number | null): string => (m == null ? DASH : m >= 1000 ? `${(m / 1000).toFixed(2)} cores` : `${Math.round(m)} mCPU`);

export const gib = (b?: number | null): string => (b == null ? DASH : b >= 2 ** 30 ? `${(b / 2 ** 30).toFixed(2)} GiB` : `${Math.round(b / 2 ** 20)} MiB`);

export function age(s?: number | null): string {
  if (s == null) return DASH;
  if (s < 60) return `${Math.round(s)} s`;
  if (s < 3600) return `${Math.floor(s / 60)} m`;
  if (s < 86400) return `${Math.floor(s / 3600)} h`;
  return `${Math.floor(s / 86400)} d`;
}

export const pctOf = (part?: number | null, whole?: number | null): number | null => (part == null || !whole ? null : (part / whole) * 100);
```

- [ ] **Step 4: Run units tests, expect PASS**

- [ ] **Step 5: Replace token values**

In `tokens.css` keep every declaration line; change only values. Light (`:root`) block, the semantic part:

```css
  --success: #16a34a;  --success-bg: color-mix(in srgb, #16a34a 10%, white);  --success-text: #15803d;
  --warning: #d97706;  --warning-bg: color-mix(in srgb, #d97706 10%, white);  --warning-text: #b45309;
  --destructive: #dc2626; --destructive-bg: color-mix(in srgb, #dc2626 9%, white); --destructive-text: #b91c1c;
  --destructive-foreground: #ffffff;
  --info: #0064cf;     --info-bg: color-mix(in srgb, #0064cf 9%, white);      --info-text: #0055b3;

  --background: #f6f8fc;  --foreground: #0f172a;
  --card: #ffffff;        --card-foreground: #0f172a;
  --popover: #ffffff;     --popover-foreground: #0f172a;
  --secondary: #eef2f8;   --secondary-foreground: #0f172a;
  --muted: #eef2f8;       --muted-foreground: #475569;
  --accent: #eef2f8;      --accent-foreground: #0f172a;
  --border: #e2e8f0;      --input: #e2e8f0;  --ring: #0064cf;
  --sidebar: #ffffff;     --sidebar-foreground: #334155;
  --sidebar-accent: #eef2f8; --sidebar-accent-foreground: #0f172a;
  --sidebar-border: #e2e8f0; --sidebar-primary: #0064cf;
```

Dark (`[data-theme="dark"]`) block:

```css
  --primary: #3b8af5; --primary-hover: #5a9df7; --primary-active: #2678e8; --primary-foreground: #ffffff;
  --primary-bg: color-mix(in srgb, #3b8af5 16%, #111a2e);

  --success: #22c55e;  --success-bg: color-mix(in srgb, #22c55e 14%, #111a2e);  --success-text: #4ade80;
  --warning: #f59e0b;  --warning-bg: color-mix(in srgb, #f59e0b 14%, #111a2e);  --warning-text: #fbbf24;
  --destructive: #ef4444; --destructive-bg: color-mix(in srgb, #ef4444 14%, #111a2e); --destructive-text: #f87171;
  --destructive-foreground: #ffffff;
  --info: #60a5fa;     --info-bg: color-mix(in srgb, #60a5fa 14%, #111a2e);     --info-text: #93c5fd;

  --background: #0b1220;  --foreground: #e6ebf5;
  --card: #111a2e;        --card-foreground: #e6ebf5;
  --popover: #111a2e;     --popover-foreground: #e6ebf5;
  --secondary: #172238;   --secondary-foreground: #e6ebf5;
  --muted: #172238;       --muted-foreground: #8a97b2;
  --accent: #172238;      --accent-foreground: #e6ebf5;
  --border: #1e2a44;      --input: #243356;  --ring: #3b8af5;  --overlay: rgba(2, 6, 23, 0.7);
  --sidebar: #0a101c;     --sidebar-foreground: #aab4c8;
  --sidebar-accent: #172238; --sidebar-accent-foreground: #e6ebf5;
  --sidebar-border: #1e2a44; --sidebar-primary: #3b8af5;

  --neutral-400: #3a4a6b; /* dots and dividers on navy */
  --elevation-xs: none; --elevation-sm: none; --elevation-md: 0 4px 12px rgba(0,0,0,0.4);
```

Leave `--blue … --slate`, `--chart-*`, radius, layout, motion, z-index as they are.

- [ ] **Step 6: Dark default**

`theme.ts`: `let current: Theme = storedTheme() ?? "dark";` and delete `systemTheme()`.
`index.html` script: replace the `matchMedia` fallback line with `if (t !== "light" && t !== "dark") t = "dark";`.

- [ ] **Step 7: Contrast check**

Run from `app/ui` a one-off node script (not committed) computing WCAG contrast for the pairs: foreground/background, muted-foreground/card, success-text/success-bg, warning-text/warning-bg, destructive-text/destructive-bg, info-text/info-bg, primary-foreground/primary — both themes. Formula: relative luminance per WCAG 2.1, ratio `(L1+0.05)/(L2+0.05)`. For `color-mix` values compute the mix in sRGB by hand (`mix = a*p + b*(1-p)` per channel). Every pair ≥ 4.5 — adjust the `*-text` value if one fails and note the final values in the task report.

- [ ] **Step 8: `make ui-check` green** (existing 22 tests + 4 new). Report done.

---

### Task 2: Grouped navigation, header freshness, fixture badge

**Files:**
- Modify: `app/ui/src/layouts/nav.ts`, `Sidebar.tsx:63-100`, `Header.tsx`
- Create: `app/ui/src/lib/freshness.ts`, `app/ui/src/layouts/Sidebar.test.tsx`, `app/ui/src/lib/freshness.test.ts`
- Modify: `app/ui/src/api.ts` (add `runnerStatus` typed shape only as `RunnerStatus`), `app/ui/src/App.tsx` (routes `/now`, `/cluster` point to placeholder components created in Tasks 6 and 9 — add the routes in those tasks, not here)

**Interfaces:**
- Produces: `NAV_GROUPS: Array<{ label: string; items: NavItem[] }>`; `NAV: NavItem[]` (flattened, same shape as today so `navItem()`/`routeMeta()` keep working); `markFresh(key: string, at: number)` (key = route root such as `/`, `/cluster`, `/now`, `/incidents`; `at` = the query's `dataUpdatedAt`), `markFixture(on: boolean)`, `useFreshness(): { last: { key: string; at: number } | null; fixture: boolean }` — `LiveAge` renders only when `last.key` equals the current route root (controller ruling, Task 2 review); `RunnerStatus = { active_run: string | null; active_stage: string | null; experiment_id?: string; mode?: string; [k: string]: unknown }`.

- [ ] **Step 1: Failing tests**

`src/lib/freshness.test.ts`:
```ts
import { act, renderHook } from "@testing-library/react";
import { markFixture, markFresh, useFreshness } from "./freshness";

it("tracks the last successful fetch and the fixture flag", () => {
  const { result } = renderHook(() => useFreshness());
  expect(result.current.lastOk).toBeNull();
  act(() => markFresh("overview"));
  expect(result.current.lastOk).not.toBeNull();
  act(() => markFixture(true));
  expect(result.current.fixture).toBe(true);
});
```

`src/layouts/Sidebar.test.tsx`:
```tsx
import { screen } from "@testing-library/react";
import { Sidebar } from "./Sidebar";
import { mockFetch, renderWithClient } from "../test/utils";

const props = { collapsed: false, onToggleCollapsed: () => {}, mobileOpen: false, onCloseMobile: () => {} };

it("renders groups and hides staff-only items for non-staff", () => {
  mockFetch([{ path: "/api/control/approvals", body: [] }]);
  renderWithClient(<Sidebar staff={false} {...props} />, { me: { username: "v", is_staff: false } });
  for (const g of ["Respond", "Agent", "Cluster", "Manage"]) expect(screen.getByText(g)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /now/i })).toHaveAttribute("href", "/now");
  expect(screen.getByRole("link", { name: /cluster/i })).toHaveAttribute("href", "/cluster");
  expect(screen.queryByRole("link", { name: /chaos/i })).toBeNull();
});
```

- [ ] **Step 2: Run both, expect FAIL** (`freshness` missing; no group labels).

- [ ] **Step 3: `freshness.ts`**

```ts
/** Last successful fetch of a page's main query + whether the backend serves fixture data. Module store, no provider. */
import { useSyncExternalStore } from "react";

type State = { lastOk: number | null; fixture: boolean };
let state: State = { lastOk: null, fixture: false };
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

export function markFresh(_key: string) {
  state = { ...state, lastOk: Date.now() };
  emit();
}
export function markFixture(on: boolean) {
  if (state.fixture !== on) {
    state = { ...state, fixture: on };
    emit();
  }
}
export function useFreshness(): State {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => state,
    () => state,
  );
}
```

- [ ] **Step 4: `nav.ts` groups**

```ts
import { Boxes, FlaskConical, LayoutDashboard, type LucideIcon, Radio, ScrollText, Settings, ShieldCheck, Siren, Zap } from "lucide-react";

export type NavItem = { to: string; label: string; icon: LucideIcon; staff?: boolean; description: string };
export type NavGroup = { label: string; items: NavItem[] };

export const NAV_GROUPS: NavGroup[] = [
  { label: "Respond", items: [
    { to: "/now", label: "Now", icon: Radio, description: "What is happening on the stand right now: active runs, runner, kill switch, approvals, chaos." },
    { to: "/incidents", label: "Incidents", icon: Siren, description: "Imported run records: localization, remediation and outcome per run." },
    { to: "/approvals", label: "Approvals", icon: ShieldCheck, staff: true, description: "Agent decisions waiting for an operator in mode human-approve." },
  ]},
  { label: "Agent", items: [
    { to: "/", label: "Overview", icon: LayoutDashboard, description: "User-facing SLO, services and the dependency graph." },
    { to: "/chaos", label: "Chaos", icon: Zap, staff: true, description: "Inject a fault into the stand and follow the run live." },
    { to: "/audit", label: "Audit", icon: ScrollText, staff: true, description: "Every actuator action with its before/after state and rollback." },
    { to: "/experiments", label: "Experiments", icon: FlaskConical, description: "Aggregated localization metrics per experiment (AC@1, AC@3, MRR, detection)." },
  ]},
  { label: "Cluster", items: [
    { to: "/cluster", label: "Cluster", icon: Boxes, description: "Nodes, pods, workloads, capacity and issues of the k3s stand (read-only)." },
  ]},
  { label: "Manage", items: [
    { to: "/settings", label: "Settings", icon: Settings, description: "Versioned configs of the detector, LLMs, policy and experiments." },
  ]},
];
export const NAV: NavItem[] = NAV_GROUPS.flatMap((g) => g.items);
```

Keep `navItem` and `routeMeta` as they are (they read `NAV`); `routeMeta` already resolves `/now` and `/cluster` through `NAV.find`.

- [ ] **Step 5: `Sidebar.tsx` grouped rendering**

Replace the `<nav>` body: iterate `NAV_GROUPS`, filter each group's items by `staff || !n.staff`, skip empty groups, render a label `<div className={cn("px-3 pt-4 pb-1 text-[11px] font-semibold tracking-wider text-muted-foreground uppercase", rail && "md:sr-only")}>{g.label}</div>` followed by the existing per-item `link` markup (unchanged). Keep `PendingBadge` on `/approvals`.

- [ ] **Step 6: `Header.tsx`**

Add three elements left of `SocketDot`:
```tsx
function LiveAge() {
  const { lastOk } = useFreshness();
  const now = useNow(1000);
  const s = useSocketStatus();
  if (lastOk == null) return null;
  const sec = Math.max(0, Math.round((now - lastOk) / 1000));
  const stale = sec > 30;
  const offline = s === "closed" && stale;
  const tone = offline ? "text-destructive-text" : stale ? "text-warning-text" : "text-success-text";
  return <span role="status" aria-atomic className={cn("text-xs tabular-nums", tone)}>{offline ? "Offline" : stale ? `Stale (${sec}s)` : `Live (${sec}s)`}</span>;
}
function FixtureBadge() {
  const { fixture } = useFreshness();
  return fixture ? <Badge variant="warning">Fixture data</Badge> : null;
}
function RunnerBadge() {
  const q = useQuery({ queryKey: ["runner-status"], queryFn: api.runnerStatus, refetchInterval: 15_000, retry: false, enabled: useIsStaff() });
  const d = q.data as RunnerStatus | undefined;
  if (!d) return null;
  return <Badge variant={d.active_run ? "info" : "secondary"}>{d.active_run ? `running · ${d.active_stage ?? "…"}` : "runner idle"}</Badge>;
}
```
Plus a refresh `Button` (`RefreshCw` icon) calling `queryClient.invalidateQueries()`. Pages call `markFresh(key)` in their query's `onSuccess` equivalent: use `useEffect(() => { if (q.dataUpdatedAt) markFresh("x"); }, [q.dataUpdatedAt])` — add this to Overview now; Cluster/Now/Incidents add it in their tasks.

- [ ] **Step 7: Run tests → PASS; `make ui-check` green.** Report done.

---

### Task 3: Cluster snapshot backend — live collectors

**Files:**
- Create: `app/web/apps/cluster/snapshot.py`, `app/web/tests/test_cluster.py`
- Modify: `app/web/apps/cluster/views.py`, `app/web/apps/cluster/urls.py`, `app/web/control/settings.py:152`

**Interfaces:**
- Produces: `build_snapshot() -> dict[str, Any]` (spec §3.1 schema); `snapshot_view` at `GET /api/cluster/snapshot` (authenticated, cached `CLUSTER_OVERVIEW_CACHE_SECONDS`); settings `CLUSTER_SOURCE` (default `"live"`), `CLUSTER_FIXTURES_DIR = REPO_APP_DIR / "web/fixtures"`.
- Collector signatures (all module-level, each takes already-built API objects so tests inject fakes): `collect_nodes(core, metrics) -> list[dict]`, `collect_pods(core, metrics, now) -> list[dict]`, `collect_workloads(apps, now) -> list[dict]`, `collect_events(core, now) -> list[dict]`, `collect_chaos(custom) -> list[dict]`, `collect_namespaces(core) -> list[str]`.

- [ ] **Step 1: Failing tests (fakes, no network)**

`tests/test_cluster.py` — build minimal fake kubernetes objects with `types.SimpleNamespace`:

```python
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from typing import Any

import pytest
from rest_framework.test import APIClient

from apps.cluster import snapshot

NOW = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)


def node(name: str, ready: str = "True") -> Any:
    return NS(
        metadata=NS(name=name, labels={"role": "control"}),
        status=NS(
            conditions=[NS(type="Ready", status=ready), NS(type="MemoryPressure", status="False")],
            capacity={"cpu": "2", "memory": "8Gi"},
            allocatable={"cpu": "1900m", "memory": "7Gi"},
            node_info=NS(kubelet_version="v1.37.1"),
        ),
    )


def pod(name: str, *, restarts: int = 0, waiting: str | None = None, terminated: str | None = None, limits: dict[str, str] | None = None) -> Any:
    state = NS(running=NS(), waiting=None, terminated=None)
    if waiting:
        state = NS(running=None, waiting=NS(reason=waiting), terminated=None)
    last = NS(terminated=NS(reason=terminated, exit_code=137, finished_at=NOW - timedelta(minutes=5))) if terminated else NS(terminated=None)
    c = NS(name="server", state=state, last_state=last, restart_count=restarts, ready=waiting is None)
    spec_c = NS(name="server", resources=NS(requests={"cpu": "100m", "memory": "64Mi"}, limits=limits))
    return NS(
        metadata=NS(name=name, namespace="boutique", owner_references=[NS(kind="ReplicaSet", name=f"{name}-abc")], creation_timestamp=NOW - timedelta(hours=1)),
        spec=NS(node_name="kpi-k3s-worker", containers=[spec_c]),
        status=NS(phase="Running", container_statuses=[c]),
    )


class FakeCore:
    def __init__(self, nodes: list[Any], pods: list[Any]) -> None:
        self._nodes, self._pods = nodes, pods

    def list_node(self) -> Any:
        return NS(items=self._nodes)

    def list_pod_for_all_namespaces(self) -> Any:
        return NS(items=self._pods)

    def list_namespace(self) -> Any:
        return NS(items=[NS(metadata=NS(name="boutique")), NS(metadata=NS(name="kube-system"))])

    def list_event_for_all_namespaces(self) -> Any:
        return NS(items=[NS(type="Warning", reason="BackOff", involved_object=NS(kind="Pod", name="checkoutservice-1", namespace="boutique"), message="Back-off restarting", count=4, last_timestamp=NOW - timedelta(minutes=2))])


class FakeMetrics:
    def __init__(self, usage: dict[str, tuple[str, str]]) -> None:
        self.usage = usage  # name -> (cpu, memory)

    def list_cluster_custom_object(self, group: str, version: str, plural: str) -> dict[str, Any]:
        if plural == "nodes":
            return {"items": [{"metadata": {"name": n}, "usage": {"cpu": c, "memory": m}} for n, (c, m) in self.usage.items() if n.startswith("kpi")]}
        return {"items": [{"metadata": {"name": n, "namespace": "boutique"}, "containers": [{"name": "server", "usage": {"cpu": c, "memory": m}}]} for n, (c, m) in self.usage.items() if not n.startswith("kpi")]}


def test_parse_quantities() -> None:
    assert snapshot.cpu_m("2") == 2000 and snapshot.cpu_m("1900m") == 1900 and snapshot.cpu_m("123456n") == 0
    assert snapshot.mem_b("8Gi") == 8 * 2**30 and snapshot.mem_b("64Mi") == 64 * 2**20 and snapshot.mem_b("1000") == 1000


def test_collect_nodes_with_usage() -> None:
    core = FakeCore([node("kpi-k3s-server"), node("kpi-k3s-worker", ready="False")], [])
    rows = snapshot.collect_nodes(core, FakeMetrics({"kpi-k3s-server": ("120m", "3300Mi")}))
    assert rows[0]["ready"] is True and rows[1]["ready"] is False
    assert rows[0]["usage"] == {"cpu_m": 120, "mem_b": 3300 * 2**20}
    assert rows[1]["usage"] is None
    assert rows[0]["allocatable"] == {"cpu_m": 1900, "mem_b": 7 * 2**30}


def test_collect_pods_states_and_usage() -> None:
    pods = [pod("cartservice-1", limits={"cpu": "300m", "memory": "128Mi"}), pod("checkoutservice-1", restarts=4, waiting="CrashLoopBackOff", terminated="OOMKilled")]
    rows = snapshot.collect_pods(FakeCore([], pods), FakeMetrics({"cartservice-1": ("285m", "90Mi")}), NOW)
    cart, chk = rows
    assert cart["limits"] == {"cpu_m": 300, "mem_b": 128 * 2**20} and cart["usage"] == {"cpu_m": 285, "mem_b": 90 * 2**20}
    assert cart["owner"] == {"kind": "ReplicaSet", "name": "cartservice-1-abc"} and cart["age_s"] == 3600 and cart["ready"] == "1/1"
    assert chk["limits"] is None and chk["usage"] is None and chk["restarts"] == 4 and chk["ready"] == "0/1"
    assert chk["containers"][0]["state"] == "waiting" and chk["containers"][0]["reason"] == "CrashLoopBackOff"
    assert chk["containers"][0]["last_termination"]["reason"] == "OOMKilled"


def test_build_snapshot_survives_a_failing_collector(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("metrics.k8s.io unavailable")

    monkeypatch.setattr(snapshot, "_clients", lambda: (FakeCore([node("kpi-k3s-server")], []), NS(list_deployment_for_all_namespaces=lambda: NS(items=[])), FakeMetrics({}), NS(list_namespaced_custom_object=boom)))
    monkeypatch.setattr(snapshot, "collect_events", boom)
    out = snapshot.build_snapshot()
    assert out["source"] == "live" and len(out["nodes"]) == 1 and out["events"] == [] and out["chaos"] == []
    assert {e["source"] for e in out["errors"]} == {"events", "chaos", "metrics"}  # no usage → metrics error too


def test_build_snapshot_without_kubeconfig_reports_every_source(settings: Any) -> None:
    settings.KUBECONFIG_VIEWER = "/nonexistent/viewer.kubeconfig"
    out = snapshot.build_snapshot()
    assert out["nodes"] == [] and out["pods"] == [] and out["metrics_status"]["available"] is False
    assert {e["source"] for e in out["errors"]} >= {"nodes", "pods", "workloads", "events", "chaos", "namespaces"}


@pytest.mark.django_db
def test_snapshot_endpoint_requires_auth_and_is_cached(client_logged_in: APIClient, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def fake() -> dict[str, Any]:
        calls["n"] += 1
        return {"t": NOW.isoformat(), "source": "live", "nodes": [], "pods": [], "workloads": [], "events": [], "chaos": [], "namespaces": [], "metrics_status": {"available": False}, "errors": []}

    monkeypatch.setattr("apps.cluster.views.build_snapshot", fake)
    assert APIClient().get("/api/cluster/snapshot").status_code in (401, 403)
    assert client_logged_in.get("/api/cluster/snapshot").status_code == 200
    client_logged_in.get("/api/cluster/snapshot")
    assert calls["n"] == 1
```

`client_logged_in` is the fixture already used in `tests/test_api.py` (reuse it: move it to `conftest.py` if it is defined locally there).

- [ ] **Step 2: Run → FAIL** (`apps.cluster.snapshot` missing).

- [ ] **Step 3: Implement `snapshot.py`**

```python
"""Read-only cluster snapshot for the UI (spec §3.1): nodes, pods, workloads, events, chaos objects,
namespaces, metrics.k8s.io usage. Each collector is isolated: a failure fills `errors` and leaves its
list empty; the endpoint never fails because one source is down. Base units: millicores, bytes, seconds.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from django.conf import settings
from kubernetes import client as k8s_client
from kubernetes import config as k8s_config

METRICS = ("metrics.k8s.io", "v1beta1")
CHAOS = ("chaos-mesh.org", "v1alpha1")
CHAOS_PLURALS = ("stresschaos", "networkchaos", "podchaos")
_SUFFIX = {"Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40, "k": 10**3, "M": 10**6, "G": 10**9}


def cpu_m(q: str | None) -> int:
    """Kubernetes CPU quantity → millicores ("2" → 2000, "1900m" → 1900, "123456n" → 0)."""
    if not q:
        return 0
    if q.endswith("n"):
        return int(int(q[:-1]) / 1_000_000)
    if q.endswith("u"):
        return int(int(q[:-1]) / 1_000)
    if q.endswith("m"):
        return int(q[:-1])
    return int(float(q) * 1000)


def mem_b(q: str | None) -> int:
    """Kubernetes memory quantity → bytes ("8Gi", "64Mi", "1000")."""
    if not q:
        return 0
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([A-Za-z]*)", q)
    if not m:
        return 0
    return int(float(m.group(1)) * _SUFFIX.get(m.group(2), 1))


def _res(d: dict[str, str] | None) -> dict[str, int] | None:
    if not d:
        return None
    return {"cpu_m": cpu_m(d.get("cpu")), "mem_b": mem_b(d.get("memory"))}


def _sum(parts: list[dict[str, int] | None]) -> dict[str, int] | None:
    known = [p for p in parts if p]
    if not known:
        return None
    return {"cpu_m": sum(p["cpu_m"] for p in known), "mem_b": sum(p["mem_b"] for p in known)}


def _age(ts: datetime | None, now: datetime) -> int | None:
    return None if ts is None else int((now - ts).total_seconds())


def _clients() -> tuple[Any, Any, Any, Any]:
    cfg = k8s_config.new_client_from_config(config_file=settings.KUBECONFIG_VIEWER)
    return k8s_client.CoreV1Api(cfg), k8s_client.AppsV1Api(cfg), k8s_client.CustomObjectsApi(cfg), k8s_client.CustomObjectsApi(cfg)


def _node_usage(metrics: Any) -> dict[str, dict[str, int]]:
    items = metrics.list_cluster_custom_object(*METRICS, "nodes").get("items", [])
    return {i["metadata"]["name"]: {"cpu_m": cpu_m(i["usage"]["cpu"]), "mem_b": mem_b(i["usage"]["memory"])} for i in items}


def _pod_usage(metrics: Any) -> dict[tuple[str, str], dict[str, int]]:
    items = metrics.list_cluster_custom_object(*METRICS, "pods").get("items", [])
    out: dict[tuple[str, str], dict[str, int]] = {}
    for i in items:
        key = (i["metadata"]["namespace"], i["metadata"]["name"])
        out[key] = {"cpu_m": sum(cpu_m(c["usage"]["cpu"]) for c in i["containers"]), "mem_b": sum(mem_b(c["usage"]["memory"]) for c in i["containers"])}
    return out


def collect_namespaces(core: Any) -> list[str]:
    return sorted(n.metadata.name for n in core.list_namespace().items)


def collect_nodes(core: Any, metrics: Any) -> list[dict[str, Any]]:
    try:
        usage = _node_usage(metrics)
    except Exception:
        usage = {}
    rows = []
    for n in core.list_node().items:
        conds = {c.type: c.status for c in n.status.conditions or []}
        rows.append(
            {
                "name": n.metadata.name,
                "role": (n.metadata.labels or {}).get("role", ""),
                "ready": conds.get("Ready") == "True",
                "kubelet": n.status.node_info.kubelet_version,
                "conditions": conds,
                "capacity": _res(n.status.capacity),
                "allocatable": _res(n.status.allocatable),
                "usage": usage.get(n.metadata.name),
            }
        )
    return rows


def _container(cs: Any) -> dict[str, Any]:
    st = cs.state
    if st is not None and st.waiting is not None:
        state, reason = "waiting", st.waiting.reason
    elif st is not None and st.terminated is not None:
        state, reason = "terminated", st.terminated.reason
    else:
        state, reason = "running", None
    last = None
    lt = getattr(cs.last_state, "terminated", None) if cs.last_state is not None else None
    if lt is not None:
        last = {"reason": lt.reason, "exit_code": lt.exit_code, "t": lt.finished_at.isoformat() if lt.finished_at else None}
    return {"name": cs.name, "state": state, "reason": reason, "last_termination": last}


def collect_pods(core: Any, metrics: Any, now: datetime) -> list[dict[str, Any]]:
    try:
        usage = _pod_usage(metrics)
    except Exception:
        usage = {}
    rows = []
    for p in core.list_pod_for_all_namespaces().items:
        statuses = p.status.container_statuses or []
        owners = p.metadata.owner_references or []
        rows.append(
            {
                "namespace": p.metadata.namespace,
                "name": p.metadata.name,
                "owner": {"kind": owners[0].kind, "name": owners[0].name} if owners else None,
                "node": p.spec.node_name,
                "phase": p.status.phase,
                "ready": f"{sum(1 for c in statuses if c.ready)}/{len(p.spec.containers)}",
                "restarts": sum(c.restart_count for c in statuses),
                "age_s": _age(p.metadata.creation_timestamp, now),
                "requests": _sum([_res(c.resources.requests) for c in p.spec.containers]),
                "limits": _sum([_res(c.resources.limits) for c in p.spec.containers]),
                "usage": usage.get((p.metadata.namespace, p.metadata.name)),
                "containers": [_container(c) for c in statuses],
            }
        )
    return rows


def collect_workloads(apps: Any, now: datetime) -> list[dict[str, Any]]:
    rows = []
    for d in apps.list_deployment_for_all_namespaces().items:
        st = d.status
        rows.append(
            {
                "namespace": d.metadata.namespace,
                "name": d.metadata.name,
                "kind": "Deployment",
                "desired": d.spec.replicas or 0,
                "ready": st.ready_replicas or 0,
                "available": st.available_replicas or 0,
                "updated": st.updated_replicas or 0,
                "image": d.spec.template.spec.containers[0].image if d.spec.template.spec.containers else "",
                "revision": (d.metadata.annotations or {}).get("deployment.kubernetes.io/revision", ""),
                "conditions": [{"type": c.type, "status": c.status, "reason": c.reason} for c in st.conditions or []],
                "age_s": _age(d.metadata.creation_timestamp, now),
            }
        )
    return rows


def collect_events(core: Any, now: datetime) -> list[dict[str, Any]]:
    since = now - timedelta(hours=1)
    rows = []
    for e in core.list_event_for_all_namespaces().items:
        t = e.last_timestamp or getattr(e, "event_time", None)
        if t is None or t < since:
            continue
        rows.append({"t": t.isoformat(), "type": e.type, "reason": e.reason, "kind": e.involved_object.kind, "name": e.involved_object.name, "namespace": e.involved_object.namespace, "message": e.message, "count": e.count or 1})
    rows.sort(key=lambda r: r["t"], reverse=True)
    return rows[:200]


def collect_chaos(custom: Any) -> list[dict[str, Any]]:
    rows = []
    for plural in CHAOS_PLURALS:
        items = custom.list_namespaced_custom_object(*CHAOS, "boutique", plural).get("items", [])
        for o in items:
            cond = {c["type"]: c["status"] for c in o.get("status", {}).get("conditions", [])}
            phase = "Finished" if cond.get("AllRecovered") == "True" else "Running" if cond.get("AllInjected") == "True" else "Pending"
            sel = o.get("spec", {}).get("selector", {}).get("labelSelectors", {})
            rows.append({"kind": o["kind"], "name": o["metadata"]["name"], "namespace": o["metadata"]["namespace"], "target": sel.get("app", ""), "phase": phase, "started": o["metadata"].get("creationTimestamp"), "duration": o.get("spec", {}).get("duration")})
    return rows


def load_fixture(name: str) -> dict[str, Any]:
    path = Path(settings.CLUSTER_FIXTURES_DIR) / name
    data: dict[str, Any] = json.loads(path.read_text())
    data["t"] = datetime.now(UTC).replace(microsecond=0).isoformat()
    data["source"] = "fixture"
    return data


def build_snapshot() -> dict[str, Any]:
    if settings.CLUSTER_SOURCE == "fixture":
        return load_fixture("cluster_snapshot.json")
    now = datetime.now(UTC).replace(microsecond=0)
    out: dict[str, Any] = {"t": now.isoformat(), "source": "live", "namespaces": [], "nodes": [], "pods": [], "workloads": [], "events": [], "chaos": [], "metrics_status": {"available": False, "source": "metrics.k8s.io", "sampled_at": None, "pods_with_usage": 0, "nodes_with_usage": 0}, "errors": []}
    try:
        core, apps, metrics, custom = _clients()
    except Exception as exc:
        out["errors"] = [{"source": s, "error": f"{type(exc).__name__}: {exc}"} for s in ("namespaces", "nodes", "pods", "workloads", "events", "chaos", "metrics")]
        return out
    jobs: list[tuple[str, Any]] = [
        ("namespaces", lambda: collect_namespaces(core)),
        ("nodes", lambda: collect_nodes(core, metrics)),
        ("pods", lambda: collect_pods(core, metrics, now)),
        ("workloads", lambda: collect_workloads(apps, now)),
        ("events", lambda: collect_events(core, now)),
        ("chaos", lambda: collect_chaos(custom)),
    ]
    for key, fn in jobs:
        try:
            out[key] = fn()
        except Exception as exc:
            out["errors"].append({"source": key, "error": f"{type(exc).__name__}: {exc}"})
    nodes_u = sum(1 for n in out["nodes"] if n.get("usage"))
    pods_u = sum(1 for p in out["pods"] if p.get("usage"))
    if nodes_u or pods_u:
        out["metrics_status"] = {"available": True, "source": "metrics.k8s.io", "sampled_at": now.isoformat(), "pods_with_usage": pods_u, "nodes_with_usage": nodes_u}
    else:
        out["errors"].append({"source": "metrics", "error": "metrics.k8s.io returned no usage"})
    return out
```

Note for `test_build_snapshot_survives_a_failing_collector`: the test patches `collect_events` on the module, so `build_snapshot` must reference `collect_events` through the module globals (as written, the lambdas do).

- [ ] **Step 4: View, URL, settings**

`settings.py` after `CLUSTER_OVERVIEW_CACHE_SECONDS`:
```python
CLUSTER_SOURCE = os.environ.get("CLUSTER_SOURCE", "live")  # live | fixture (synthetic data, see ADR-028)
CLUSTER_FIXTURES_DIR = Path(os.environ.get("CLUSTER_FIXTURES_DIR", REPO_APP_DIR / "web/fixtures"))
```
`views.py`: `from apps.cluster.snapshot import build_snapshot, load_fixture`; add
```python
SNAPSHOT_KEY = "cluster-snapshot"


@api_view(["GET"])
def snapshot_view(request: Request) -> Response:
    data = cache.get(SNAPSHOT_KEY)
    if data is None:
        data = build_snapshot()
        cache.set(SNAPSHOT_KEY, data, settings.CLUSTER_OVERVIEW_CACHE_SECONDS)
    return Response(data)
```
and at the top of `build_overview()`: `if settings.CLUSTER_SOURCE == "fixture": return load_fixture("cluster_overview.json")`.
`urls.py`: `path("snapshot", views.snapshot_view, name="cluster-snapshot")`.

- [ ] **Step 5: Run `tests/test_cluster.py` → PASS; `make check` green** (ruff, mypy strict — annotate the fakes with `Any`). Report done.

---

### Task 4: Synthetic fixture generator and fixture mode

**Files:**
- Create: `app/web/scripts/make_cluster_fixture.py`, `app/web/fixtures/cluster_snapshot.json`, `app/web/fixtures/cluster_overview.json`
- Modify: `app/web/tests/test_cluster.py` (append), `app/Makefile` (target `web-fixture`), `app/.env.example` or the env docs if one exists (`CLUSTER_SOURCE=`)

**Interfaces:**
- Consumes: `load_fixture(name)` and `settings.CLUSTER_SOURCE` from Task 3.
- Produces: the two JSON files (spec §3.4 content); `make web-fixture` regenerates them; `make web-dev` honours `CLUSTER_SOURCE=fixture` from the environment.

- [ ] **Step 1: Failing tests (append to `test_cluster.py`)**

```python
import subprocess
import sys


def test_fixture_generator_is_deterministic(tmp_path: Path) -> None:
    script = Path(settings.REPO_APP_DIR) / "web/scripts/make_cluster_fixture.py"
    subprocess.run([sys.executable, str(script), "--out", str(tmp_path)], check=True)
    first = (tmp_path / "cluster_overview.json").read_text(), (tmp_path / "cluster_snapshot.json").read_text()
    subprocess.run([sys.executable, str(script), "--out", str(tmp_path)], check=True)
    assert first == ((tmp_path / "cluster_overview.json").read_text(), (tmp_path / "cluster_snapshot.json").read_text())  # deterministic
    snap = json.loads(first[1])
    assert snap["source"] == "fixture" and "synthetic" in snap["note"]
    assert len(snap["nodes"]) == 2 and all(n["ready"] for n in snap["nodes"])
    names = {w["name"] for w in snap["workloads"]}
    assert {"frontend", "cartservice", "checkoutservice", "loadgenerator", "frontend-proxy"} <= names and len(names) == 13
    cart = next(p for p in snap["pods"] if p["name"].startswith("cartservice"))
    assert cart["usage"]["cpu_m"] >= 0.95 * cart["limits"]["cpu_m"]
    chk = next(p for p in snap["pods"] if p["name"].startswith("checkoutservice"))
    assert chk["restarts"] == 4 and chk["containers"][0]["last_termination"]["reason"] == "OOMKilled"
    rec = next(w for w in snap["workloads"] if w["name"] == "recommendationservice")
    assert rec["desired"] == 2 and rec["updated"] == 1
    assert len(snap["events"]) == 12 and len(snap["chaos"]) == 1 and snap["chaos"][0]["target"] == "cartservice"


@pytest.mark.django_db
def test_fixture_mode_serves_snapshot_and_overview(client_logged_in: APIClient, settings: Any) -> None:
    settings.CLUSTER_SOURCE = "fixture"
    from django.core.cache import cache

    cache.clear()
    snap = client_logged_in.get("/api/cluster/snapshot").json()
    over = client_logged_in.get("/api/cluster/overview").json()
    assert snap["source"] == "fixture" and over["source"] == "fixture"
    assert len(snap["pods"]) >= 14 and len(over["services"]) == 12 and over["graph"]["edges"]
```

Add `import json` and `from django.conf import settings` (module-level) at the top of the test file; the pytest `settings` fixture shadows it inside the second test, which is intended.

- [ ] **Step 2: Run → FAIL** (script missing).

- [ ] **Step 3: Write the generator**

`app/web/scripts/make_cluster_fixture.py` (stdlib only, run with `uv run python web/scripts/make_cluster_fixture.py` from `app/`):

```python
"""Synthetic cluster snapshot + overview for UI development (ADR-028). Deterministic (seed 42).

Shapes follow apps/cluster/snapshot.py and apps/cluster/views.build_overview exactly; numbers sit in the
ranges measured on the stand (soak 03.10.2026: nodes ≈ 5 % CPU, 3.3 / 1.0 GiB) but are NOT measurements.
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

NOTE = "synthetic data for UI development; not a measurement"
T0 = datetime(2026, 10, 12, 12, 0, tzinfo=UTC)
GI, MI = 2**30, 2**20
SERVICES = ["frontend", "checkoutservice", "productcatalogservice", "currencyservice", "paymentservice", "emailservice", "recommendationservice", "cartservice", "shippingservice", "adservice", "redis-cart", "loadgenerator"]
LIMITS = {"frontend": (300, 256), "cartservice": (300, 128), "checkoutservice": (200, 128), "adservice": (300, 300), "redis-cart": (125, 256), "loadgenerator": (500, 512), "frontend-proxy": (200, 128)}
EDGES = [("frontend", "cartservice", 1200), ("frontend", "productcatalogservice", 3100), ("frontend", "currencyservice", 2900), ("frontend", "recommendationservice", 900), ("frontend", "checkoutservice", 160), ("frontend", "adservice", 800), ("frontend", "shippingservice", 300), ("checkoutservice", "cartservice", 160), ("checkoutservice", "productcatalogservice", 320), ("checkoutservice", "currencyservice", 480), ("checkoutservice", "paymentservice", 160), ("checkoutservice", "emailservice", 160), ("checkoutservice", "shippingservice", 160), ("recommendationservice", "productcatalogservice", 900), ("cartservice", "redis-cart", 1360), ("frontend-proxy", "frontend", 5400), ("loadgenerator", "frontend-proxy", 5400)]


def res(cpu_m: int, mem_mi: int) -> dict[str, int]:
    return {"cpu_m": cpu_m, "mem_b": mem_mi * MI}


def pod(rng: random.Random, name: str, suffix: str, *, age_h: float, restarts: int = 0, waiting: str | None = None, oom: bool = False, cpu_share: float | None = None) -> dict:
    lim_cpu, lim_mem = LIMITS.get(name, (200, 128))
    cpu = int(lim_cpu * (cpu_share if cpu_share is not None else rng.uniform(0.03, 0.25)))
    mem = int(lim_mem * MI * rng.uniform(0.25, 0.6))
    last = {"reason": "OOMKilled", "exit_code": 137, "t": (T0 - timedelta(minutes=9)).isoformat()} if oom else None
    state = {"name": "server", "state": "waiting" if waiting else "running", "reason": waiting, "last_termination": last}
    return {"namespace": "boutique", "name": f"{name}-{suffix}", "owner": {"kind": "ReplicaSet", "name": f"{name}-{suffix[:10]}"}, "node": "kpi-k3s-worker", "phase": "Running", "ready": "0/1" if waiting else "1/1", "restarts": restarts, "age_s": int(age_h * 3600), "requests": res(lim_cpu // 2, lim_mem // 2), "limits": res(lim_cpu, lim_mem), "usage": None if waiting else {"cpu_m": cpu, "mem_b": mem}, "containers": [state]}


def build(rng: random.Random) -> tuple[dict, dict]:
    sfx = lambda: "".join(rng.choices("abcdefghijklmnopqrstuvwxyz0123456789", k=10)) + "-" + "".join(rng.choices("abcdefghijklmnopqrstuvwxyz0123456789", k=5))  # noqa: E731
    pods, workloads = [], []
    for name in [*SERVICES, "frontend-proxy"]:
        age = rng.uniform(20, 70)
        if name == "cartservice":
            pods.append(pod(rng, name, sfx(), age_h=age, cpu_share=0.96))
        elif name == "checkoutservice":
            pods.append(pod(rng, name, sfx(), age_h=age, restarts=4, oom=True))
        elif name == "recommendationservice":
            pods.append(pod(rng, name, sfx(), age_h=age))
            pods.append(pod(rng, name, sfx(), age_h=0.02, waiting="ContainerCreating"))
        else:
            pods.append(pod(rng, name, sfx(), age_h=age))
        desired = 2 if name == "recommendationservice" else 1
        workloads.append({"namespace": "boutique", "name": name, "kind": "Deployment", "desired": desired, "ready": 1, "available": 1, "updated": 1, "image": f"ghcr.io/example/{name}:v0.10.7", "revision": "3" if name == "recommendationservice" else "1", "conditions": [{"type": "Available", "status": "True", "reason": "MinimumReplicasAvailable"}], "age_s": int(age * 3600)})
    events = []
    reasons = [("Warning", "BackOff", "Pod", "checkoutservice", "Back-off restarting failed container server"), ("Warning", "Unhealthy", "Pod", "cartservice", "Liveness probe failed: timeout"), ("Normal", "ScalingReplicaSet", "Deployment", "recommendationservice", "Scaled up replica set to 2"), ("Normal", "Pulled", "Pod", "recommendationservice", "Container image already present on machine"), ("Normal", "Created", "Pod", "recommendationservice", "Created container server"), ("Warning", "OOMKilling", "Node", "kpi-k3s-worker", "Memory cgroup out of memory: Killed process (server)")]
    for i in range(12):
        typ, reason, kind, name, msg = reasons[i % len(reasons)]
        events.append({"t": (T0 - timedelta(minutes=2 + 4 * i)).isoformat(), "type": typ, "reason": reason, "kind": kind, "name": name if kind != "Pod" else next(p["name"] for p in pods if p["name"].startswith(name)), "namespace": "boutique" if kind != "Node" else "", "message": msg, "count": 1 + i % 4})
    nodes = [
        {"name": "kpi-k3s-server", "role": "control", "ready": True, "kubelet": "v1.37.1", "conditions": {"Ready": "True", "MemoryPressure": "False", "DiskPressure": "False", "PIDPressure": "False"}, "capacity": res(2000, 8 * 1024), "allocatable": res(1900, 7 * 1024 + 512), "usage": {"cpu_m": 110, "mem_b": int(3.3 * GI)}},
        {"name": "kpi-k3s-worker", "role": "workload", "ready": True, "kubelet": "v1.37.1", "conditions": {"Ready": "True", "MemoryPressure": "False", "DiskPressure": "False", "PIDPressure": "False"}, "capacity": res(2000, 8 * 1024), "allocatable": res(1900, 7 * 1024 + 512), "usage": {"cpu_m": sum(p["usage"]["cpu_m"] for p in pods if p["usage"]) + 60, "mem_b": int(1.0 * GI)}},
    ]
    chaos = [{"kind": "StressChaos", "name": "rc-cpu-cartservice-01", "namespace": "boutique", "target": "cartservice", "phase": "Running", "started": (T0 - timedelta(minutes=6)).isoformat(), "duration": "10m"}]
    snapshot = {"t": T0.isoformat(), "source": "fixture", "note": NOTE, "namespaces": ["boutique", "chaos-mesh", "kube-system", "monitoring"], "nodes": nodes, "pods": pods, "workloads": workloads, "events": events, "chaos": chaos, "metrics_status": {"available": True, "source": "metrics.k8s.io", "sampled_at": T0.isoformat(), "pods_with_usage": sum(1 for p in pods if p["usage"]), "nodes_with_usage": 2}, "errors": []}
    services = []
    for name in SERVICES:
        base = rng.uniform(8, 40)
        degraded = name == "cartservice"
        services.append({"service": name, "traced": name in {"frontend", "checkoutservice", "productcatalogservice", "currencyservice", "paymentservice", "emailservice", "recommendationservice"}, "cpu_ratio": round(rng.uniform(0.03, 0.25) if not degraded else 0.96, 3), "mem_bytes": int(rng.uniform(40, 110) * MI), "p50_ms": round(base * 0.6, 1), "p99_ms": round(base * (6 if degraded else 1.05), 1), "p99_ref_ms": round(base, 1), "error_rate": 0.0, "degraded": degraded})
    overview = {"t": T0.isoformat(), "source": "fixture", "note": NOTE, "nodes": [{"name": n["name"], "role": n["role"], "ready": True, "cpu_capacity": "2", "memory_capacity": "8Gi", "kubelet": "v1.37.1"} for n in nodes], "frontend": {"p99_ms": 212.4, "error_rate": 0.0, "rps": 5.5}, "services": services, "graph": {"nodes": sorted({a for a, _, _ in EDGES} | {b for _, b, _ in EDGES}), "edges": [{"parent": a, "child": b, "calls": c} for a, b, c in EDGES]}}
    return snapshot, overview


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(Path(__file__).resolve().parent.parent / "fixtures"))
    ap.add_argument("--seed", type=int, default=42)
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    snapshot, overview = build(random.Random(a.seed))
    (out / "cluster_snapshot.json").write_text(json.dumps(snapshot, indent=2) + "\n")
    (out / "cluster_overview.json").write_text(json.dumps(overview, indent=2) + "\n")


if __name__ == "__main__":
    main()
```

Workload count: the 12 catalogue services (`rcagent_core.catalog.SERVICES`, incl. `loadgenerator` and `redis-cart`) plus `frontend-proxy` = 13 Deployments, matching the stand.

- [ ] **Step 4: Generate the files and add the Make target**

```makefile
web-fixture: ## Regenerate synthetic cluster fixtures (ADR-028) in web/fixtures/
	cd web && uv run python scripts/make_cluster_fixture.py
```
Add `web-fixture` to the `.PHONY` line next to `web-migrate`. Run `make web-fixture`. Check the two files into git later with the code (Dmytro's instruction).

- [ ] **Step 5: Run `tests/test_cluster.py` → PASS; `make check` green.** Report done, including the exact command for fixture mode: `CLUSTER_SOURCE=fixture make web-dev`.

---

### Task 5: Issue derivation and cluster types

**Files:**
- Modify: `app/ui/src/api.ts` (types + `api.snapshot`)
- Create: `app/ui/src/lib/clusterIssues.ts`, `app/ui/src/lib/clusterIssues.test.ts`, `app/ui/src/test/clusterFixture.ts`

**Interfaces:**
- Produces (api.ts):
```ts
export type Res = { cpu_m: number; mem_b: number };
export type ClusterNode = { name: string; role: string; ready: boolean; kubelet: string; conditions: Record<string, string>; capacity: Res | null; allocatable: Res | null; usage: Res | null };
export type ContainerState = { name: string; state: "running" | "waiting" | "terminated"; reason: string | null; last_termination: { reason: string | null; exit_code: number | null; t: string | null } | null };
export type ClusterPod = { namespace: string; name: string; owner: { kind: string; name: string } | null; node: string | null; phase: string; ready: string; restarts: number; age_s: number | null; requests: Res | null; limits: Res | null; usage: Res | null; containers: ContainerState[] };
export type ClusterWorkload = { namespace: string; name: string; kind: "Deployment"; desired: number; ready: number; available: number; updated: number; image: string; revision: string; conditions: Array<{ type: string; status: string; reason: string | null }>; age_s: number | null };
export type ClusterEvent = { t: string; type: "Normal" | "Warning"; reason: string; kind: string; name: string; namespace: string; message: string; count: number };
export type ChaosObject = { kind: string; name: string; namespace: string; target: string; phase: "Pending" | "Running" | "Finished"; started: string | null; duration: string | null };
export type ClusterSnapshot = { t: string; source: "live" | "fixture"; note?: string; namespaces: string[]; nodes: ClusterNode[]; pods: ClusterPod[]; workloads: ClusterWorkload[]; events: ClusterEvent[]; chaos: ChaosObject[]; metrics_status: { available: boolean; source: string; sampled_at: string | null; pods_with_usage: number; nodes_with_usage: number }; errors: Array<{ source: string; error: string }> };
```
  `api.snapshot: () => request<ClusterSnapshot>("/api/cluster/snapshot")`; `Overview` gains `source?: "live" | "fixture"`.
- Produces (clusterIssues.ts): `type Severity = "critical" | "warning" | "info"`; `type Issue = { id: string; severity: Severity; kind: "Node" | "Pod" | "Deployment" | "Chaos" | "Event"; namespace: string; name: string; title: string; detail: string; count: number; link: string }`; `deriveIssues(s: ClusterSnapshot, nowMs?: number): Issue[]` (sorted critical → warning → info, then name); `clusterHealth(issues: Issue[]): "healthy" | "degraded" | "critical"`; `issueCounts(issues): Record<Severity, number>`.
- `link` format: `/cluster?tab=resources&kind=<pods|workloads|events>&q=<name>` (consumed by Task 7).

- [ ] **Step 1: Shared test fixture `src/test/clusterFixture.ts`** — a hand-written `ClusterSnapshot` named `healthySnapshot` (2 ready nodes, 3 pods `frontend-a`, `cartservice-a`, `checkoutservice-a` all running with limits and usage at 20 %, 3 workloads 1/1, no events, no chaos, metrics available, errors []) and a helper `withPod(s, patch)` / `withWorkload(s, patch)` that return a deep-cloned snapshot with one object replaced by `name`.

- [ ] **Step 2: Failing tests `clusterIssues.test.ts`** — one `it` per rule:

```ts
import { healthySnapshot as H, withPod, withWorkload } from "../test/clusterFixture";
import { clusterHealth, deriveIssues } from "./clusterIssues";

const sev = (s: Parameters<typeof deriveIssues>[0], now?: number) => deriveIssues(s, now).map((i) => `${i.severity}:${i.kind}:${i.name}`);

it("healthy snapshot has no issues", () => { expect(deriveIssues(H)).toEqual([]); expect(clusterHealth([])).toBe("healthy"); });
it("node not ready is critical", () => { const s = { ...H, nodes: [{ ...H.nodes[0], ready: false }, H.nodes[1]] }; expect(sev(s)).toContain(`critical:Node:${H.nodes[0].name}`); });
it("CrashLoopBackOff is critical", () => { const s = withPod(H, { name: "checkoutservice-a", containers: [{ name: "server", state: "waiting", reason: "CrashLoopBackOff", last_termination: null }] }); expect(sev(s)).toContain("critical:Pod:checkoutservice-a"); });
it("OOMKilled within an hour is critical, older is not", () => {
  const now = Date.parse("2026-10-12T12:00:00Z");
  const lt = (min: number) => ({ reason: "OOMKilled", exit_code: 137, t: new Date(now - min * 60_000).toISOString() });
  expect(sev(withPod(H, { name: "checkoutservice-a", containers: [{ name: "server", state: "running", reason: null, last_termination: lt(9) }] }), now)).toContain("critical:Pod:checkoutservice-a");
  expect(deriveIssues(withPod(H, { name: "checkoutservice-a", containers: [{ name: "server", state: "running", reason: null, last_termination: lt(90) }] }), now)).toEqual([]);
});
it("pod phase Failed is critical", () => { expect(sev(withPod(H, { name: "frontend-a", phase: "Failed" }))).toContain("critical:Pod:frontend-a"); });
it("workload with zero ready of desired>0 is critical; desired 0 is healthy", () => {
  expect(sev(withWorkload(H, { name: "frontend", ready: 0, available: 0 }))).toContain("critical:Deployment:frontend");
  expect(deriveIssues(withWorkload(H, { name: "frontend", desired: 0, ready: 0, available: 0, updated: 0 }))).toEqual([]);
});
it("ready < desired is warning", () => { expect(sev(withWorkload(H, { name: "frontend", desired: 2 }))).toContain("warning:Deployment:frontend"); });
it("restarts >= 3 is warning", () => { expect(sev(withPod(H, { name: "cartservice-a", restarts: 3 }))).toContain("warning:Pod:cartservice-a"); });
it("Pending longer than 60 s is warning, shorter is not", () => {
  expect(sev(withPod(H, { name: "cartservice-a", phase: "Pending", age_s: 61 }))).toContain("warning:Pod:cartservice-a");
  expect(deriveIssues(withPod(H, { name: "cartservice-a", phase: "Pending", age_s: 20 }))).toEqual([]);
});
it("usage above 90 % of limit is warning; missing limit or usage is silent", () => {
  expect(sev(withPod(H, { name: "cartservice-a", limits: { cpu_m: 300, mem_b: 1 }, usage: { cpu_m: 285, mem_b: 0 } }))).toContain("warning:Pod:cartservice-a");
  expect(deriveIssues(withPod(H, { name: "cartservice-a", limits: null, usage: { cpu_m: 999, mem_b: 999 } }))).toEqual([]);
  expect(deriveIssues(withPod(H, { name: "cartservice-a", limits: { cpu_m: 0, mem_b: 0 }, usage: null }))).toEqual([]);
});
it("active chaos is warning, finished is not", () => {
  const c = { kind: "StressChaos", name: "rc-1", namespace: "boutique", target: "cartservice", phase: "Running" as const, started: null, duration: null };
  expect(sev({ ...H, chaos: [c] })).toContain("warning:Chaos:rc-1");
  expect(deriveIssues({ ...H, chaos: [{ ...c, phase: "Finished" }] })).toEqual([]);
});
it("rollout in progress is info; uncovered Warning events are info grouped by object and reason", () => {
  expect(sev(withWorkload(H, { name: "frontend", desired: 2, ready: 2, updated: 1 }))).toContain("info:Deployment:frontend");
  const e = { t: H.t, type: "Warning" as const, reason: "FailedScheduling", kind: "Pod", name: "x", namespace: "boutique", message: "m", count: 2 };
  const issues = deriveIssues({ ...H, events: [e, { ...e, count: 3 }] });
  expect(issues).toHaveLength(1);
  expect(issues[0]).toMatchObject({ severity: "info", kind: "Event", count: 5 });
});
it("sorts critical first and computes health", () => {
  const s = withWorkload(withPod(H, { name: "cartservice-a", restarts: 5 }), { name: "frontend", ready: 0, available: 0 });
  const issues = deriveIssues(s);
  expect(issues[0].severity).toBe("critical");
  expect(clusterHealth(issues)).toBe("critical");
  expect(clusterHealth(deriveIssues(withPod(H, { name: "cartservice-a", restarts: 5 })))).toBe("degraded");
});
```

- [ ] **Step 3: Run → FAIL.**

- [ ] **Step 4: Implement `clusterIssues.ts`** — one small function per rule, each returning `Issue[]`, concatenated and sorted. `id` = `${severity}:${kind}:${namespace}/${name}:${rule}`. OOM rule uses `nowMs ?? Date.now()` and `t` of `last_termination`. Usage rule: both `limits` and `usage` non-null and the limit > 0 for the compared dimension. Event grouping: key `${kind}/${namespace}/${name}:${reason}`, `count` summed; skip events whose object already has a critical/warning issue (`BackOff`, `Unhealthy`, `OOMKilling` on a pod already flagged). Titles: `Node ${name}` / `Pod ${ns}/${name}` / `Deployment ${ns}/${name}` / `${kind} ${name}`; details like `node not_ready`, `crash loop (CrashLoopBackOff)`, `OOMKilled 9 min ago`, `0 of 1 replicas ready`, `restarts 5`, `pending 61 s`, `cpu 95 % of limit`, `chaos StressChaos running on cartservice`, `rollout 1 of 2 updated`, `FailedScheduling ×5`.

- [ ] **Step 5: Run → PASS; `make ui-check` green.** Report done.

---

### Task 6: Primitives — RingStat, CapacityBar, SeverityPill, Freshness, SectionTabs, IssueList, StageStepper

**Files:**
- Create under `app/ui/src/components/ui/`: `ring-stat.tsx`, `capacity-bar.tsx`, `severity-pill.tsx`, `freshness.tsx`, `section-tabs.tsx`, `issue-list.tsx`, `stage-stepper.tsx`, and `primitives.test.tsx`

**Interfaces (props):**
- `RingStat { label: string; value: number; total?: number; icon?: LucideIcon; hint?: string; tone?: StatusTone }` — ring only when `total` given; aria-label `${label} ${value} of ${total} (${pct} %)` or `${label} ${value}`.
- `CapacityBar { title: string; used: number | null; requested: number | null; limited: number | null; allocatable: number | null; format: (n: number | null) => string }` — rows "In use" and "Reserved by requests" with `% of allocatable` text; four cells Requested / Limited / Allocatable / Usage; `role="meter"` with `aria-valuenow`, `aria-valuemin=0`, `aria-valuemax=100`, `aria-label`.
- `SeverityPill { severity: "critical" | "warning" | "info" | "healthy" | "stale" | "degraded" }` → `Badge` variants destructive / warning / info / success / secondary / warning, text = severity.
- `Freshness { t: string | null; staleAfterS?: number (30); unavailable?: boolean }` → `Fresh` / `Stale` / `Unavailable`, `role="status"`.
- `SectionTabs { tabs: Array<{ id: string; label: string; count?: number }>; param?: string ("tab"); defaultTab: string; children: (active: string) => ReactNode }` — reads/writes `useSearchParams`, renders `Tabs`/`TabsList`/`TabsTrigger` from `tabs.tsx`.
- `IssueList { issues: Issue[]; limit?: number; showBar?: boolean }` — stacked severity bar (widths by share, each segment `title` + legend text "critical 2 · warning 2 · info 0"), rows `SeverityPill` + title + detail as `<Link to={issue.link}>`; "N more" link when truncated.
- `StageStepper { stages: string[]; current: string | null; failed?: boolean; labels?: (s: string) => string }` — `<ol>` with `aria-current="step"` on the current `<li>`; done steps success dot, current info dot (pulsing unless `prefers-reduced-motion`), future neutral; `failed` paints current destructive.

- [ ] **Step 1: Failing tests `primitives.test.tsx`** (Testing Library, `MemoryRouter` from `renderWithClient`): RingStat aria-label "Pods running 4 of 4 (100 %)"; CapacityBar meter `aria-valuenow` 27 for used 2120 / allocatable 7850 and text "27 % of allocatable", and "—" cells when `used` null; SeverityPill renders text "critical"; Freshness: t = now → "Fresh", t = now − 60 s → "Stale", `unavailable` → "Unavailable"; SectionTabs: clicking "Issues" sets `?tab=issues` (assert via `useSearchParams` in a probe child) and renders `children("issues")`; IssueList with 3 issues and `limit: 2` shows "1 more"; StageStepper marks `aria-current="step"` on `ranked` and has no `aria-current` elsewhere.

- [ ] **Step 2: Run → FAIL.** 
- [ ] **Step 3: Implement all seven components.** RingStat SVG: `viewBox 0 0 40 40`, circle r=16, stroke-dasharray `2π·16`, dashoffset by percentage, `stroke-linecap round`, track `stroke-muted`, value stroke by tone (`stroke-success` ≥ 100 %, `stroke-warning` < 100 %, `stroke-destructive` = 0 when total > 0), number 28 px tabular to the right, label small caps above, hint below. CapacityBar bars: `h-1.5 rounded-full bg-muted` track, fill `bg-primary` with `width: pct%`, `transition-[width] duration-[var(--duration-slow)]`.
- [ ] **Step 4: Run → PASS; `make ui-check` green.** Report done.

---

### Task 7: Cluster page — Overview, Issues, Topology, Resources tabs

**Files:**
- Create: `app/ui/src/pages/Cluster.tsx`, `app/ui/src/pages/cluster/OverviewTab.tsx`, `IssuesTab.tsx`, `TopologyTab.tsx`, `ResourcesTab.tsx`, `app/ui/src/pages/Cluster.test.tsx`
- Modify: `app/ui/src/App.tsx` (route `/cluster`), `app/ui/src/layouts/nav.ts` (`routeMeta`: `/cluster` title "Cluster")

**Interfaces:**
- Consumes: `api.snapshot`, `api.overview`, `deriveIssues`, `clusterHealth`, `issueCounts`, primitives of Task 6, `cores`/`gib`/`age`/`pctOf`, `markFresh`, `markFixture`, `DependencyGraph`.
- Produces: `ClusterPage` (default tab `overview`); URL contract `?tab=overview|issues|topology|resources&kind=workloads|pods|events&ns=<namespace>&q=<text>&severity=<sev>`.

- [ ] **Step 1: Failing page tests `Cluster.test.tsx`** using `mockFetch([{ path: "/api/cluster/snapshot", body: fixtureSnapshot }, { path: "/api/cluster/overview", body: {...graph} }])` where `fixtureSnapshot` is imported from `../../web/fixtures/cluster_snapshot.json`? **No** — vitest must not reach outside `app/ui`; copy the generated JSON into `src/test/cluster_snapshot.fixture.json` in this task (a comment at the top of the test says it is a copy of `web/fixtures/cluster_snapshot.json` as generated by `make web-fixture`, regenerate both together).
  - Overview tab: text "Nodes ready 2 of 2", "Pods running", the health badge "Critical" (checkoutservice OOMKilled), "Partial visibility" absent; "Fixture data" appears in the header area → assert `markFixture` was called by checking `useFreshness().fixture === true` via a probe; Grouped issues lists "Pod boutique/checkoutservice-…" first.
  - With `errors: [{source: "events", error: "x"}]` → "Partial visibility" visible with the tooltip text containing "events".
  - With `metrics_status.available = false` and all `usage: null` → the Top pod usage card shows "No usage metrics" and the capacity card's Usage cell shows "—".
  - Issues tab (`MemoryRouter initialEntries={["/cluster?tab=issues&severity=warning"]}`): only warning rows.
  - Resources tab `?tab=resources&kind=pods&q=cart`: one row, containing "cartservice"; a pod without limits and usage renders "—" in cpu and mem cells (add such a pod to the fixture copy inline in the test).

- [ ] **Step 2: Run → FAIL.**

- [ ] **Step 3: Implement**

`Cluster.tsx`:
```tsx
export function ClusterPage() {
  const q = useQuery({ queryKey: ["cluster-snapshot"], queryFn: api.snapshot, refetchInterval: 5000 });
  const g = useQuery({ queryKey: ["overview"], queryFn: api.overview, refetchInterval: 15000 });
  useEffect(() => { if (q.dataUpdatedAt) { markFresh("/cluster", q.dataUpdatedAt); markFixture(q.data?.source === "fixture"); } }, [q.dataUpdatedAt, q.data?.source]);
  const issues = useMemo(() => (q.data ? deriveIssues(q.data) : []), [q.data]);
  // header: PageHeader + health badge + Freshness(q.data?.t); loading/error states as in Overview.tsx
  return (
    <SectionTabs tabs={[{ id: "overview", label: "Overview" }, { id: "issues", label: "Issues", count: issues.length }, { id: "topology", label: "Topology" }, { id: "resources", label: "Resources" }]} defaultTab="overview">
      {(tab) => tab === "overview" ? <OverviewTab s={d} issues={issues} /> : tab === "issues" ? <IssuesTab s={d} issues={issues} /> : tab === "topology" ? <TopologyTab graph={g.data?.graph} issues={issues} /> : <ResourcesTab s={d} />}
    </SectionTabs>
  );
}
```

`OverviewTab`: grid as in the screenshot — health card (title "Cluster health", `SeverityPill` of `clusterHealth`, `Partial visibility` badge with `Tooltip` listing `errors`, snapshot time, "Review issues" `Button` link to `?tab=issues`); four `RingStat`s (Nodes ready/total, Pods running = `phase === "Running"` / total, Workloads ready = `ready >= desired && desired > 0` / total, Namespaces count without ring); two `CapacityBar`s summing over nodes (`used = Σ usage`, `requested = Σ pods.requests`, `limited = Σ pods.limits`, `allocatable = Σ allocatable`; `format: cores` / `gib`); metrics strip (`Freshness t={metrics_status.sampled_at} unavailable={!available}`, "source metrics.k8s.io", "N pod metrics; M node metrics"); `IssueList issues limit={6} showBar`; Top pod usage card: pods with `usage` sorted by `usage.cpu_m` desc, top 8, each row name, `cores(usage.cpu_m)`, `gib(usage.mem_b)`, bar = `pctOf(usage.cpu_m, limits?.cpu_m ?? requests?.cpu_m)` or no bar; `EmptyState compact title="No usage metrics"` when none.

`IssuesTab`: `FilterBar` (existing) with `Select`s severity / kind / namespace bound to search params; `IssueList` full.

`TopologyTab`: `DependencyGraph nodes edges degraded={new Set(issues.filter(i => i.kind === "Pod" || i.kind === "Deployment").map(i => i.name.split("-")[0]))}` — service name is the workload name; for pods take `owner.name` prefix up to the ReplicaSet hash (`name.replace(/-[a-z0-9]{8,10}-[a-z0-9]{5}$/, "")`). Put that helper `serviceOfPod(pod)` in `clusterIssues.ts` with a test.

`ResourcesTab`: `Tabs`-style kind switch bound to `?kind=`; namespace `Select` from `s.namespaces`; search `Input` bound to `?q=` (case-insensitive substring on name); three tables per spec §3.3; `age()` for ages; pods: `cores(usage?.cpu_m)/cores(limits?.cpu_m)` style cells "285 mCPU / 300 mCPU", "—" when null; restarts ≥ 3 in `text-warning-text`; phase as `Badge`.

- [ ] **Step 4: Route** `<Route path="/cluster" element={<ClusterPage />} />`.
- [ ] **Step 5: Run → PASS; `make ui-check` green.** Report done.

---

### Task 8: `LiveRun` model, upsert in `events_view`, `GET /api/control/live`

**Files:**
- Modify: `app/web/apps/control/models.py`, `views.py` (`events_view`, new `live_view`), `urls.py`, `serializers.py` (`LiveRunSerializer`)
- Create: `app/web/apps/control/live.py`, `app/web/apps/control/migrations/0004_liverun.py` (via `makemigrations`), `app/web/tests/test_live.py`

**Interfaces:**
- Produces: `LiveRun` fields per spec §4.1 (`run_id` unique, `source`, `experiment_id`, `scenario_id`, `fault_type`, `target`, `configuration`, `llm`, `mode`, `stage`, `stages` JSON list, `t_started`, `t_updated`, `status` in `active|done|failed`, `incident` FK nullable to `apps.incidents.Incident`); `record_stage(run_id: str, stage: str, detail: Any, source: str, t: datetime, incident: Incident | None = None) -> LiveRun`; `live_state(now: datetime, staff: bool, snapshot_fn: Callable[[], dict[str, Any]]) -> dict` = `{runs, runner, kill_switch, approvals_pending, chaos_active, budget}`; `STALE_AFTER = timedelta(minutes=40)`; `TERMINAL = {"record_written": "done", "failed": "failed"}`.
- `GET /api/control/live` (IsAuthenticated; `kill_switch`/`budget`/`runner` are fetched only for staff, else `null`).

- [ ] **Step 1: Failing tests `test_live.py`** (reuse `services`, `staff`, `plain_user`, `bearer`, tokens from `test_control.py` — move those fixtures and `FakeServices` into `conftest.py` in this task so both files share them):

```python
@pytest.mark.django_db
def test_stage_events_build_a_live_run(services: FakeServices) -> None:
    c = bearer(RUNNER_TOKEN)
    for stage, detail in [("queued", {"experiment_id": "ui", "scenario_id": "cpu_stress-cartservice", "fault_type": "cpu_stress", "target": "cartservice", "configuration": "full", "llm": "claude-haiku", "mode": "auto"}), ("baseline", {}), ("ranked", {"top3": ["cartservice", "frontend", "checkoutservice"]})]:
        assert c.post("/api/control/events", {"run_id": "r1", "stage": stage, "detail": detail}, format="json").status_code == 202
    run = LiveRun.objects.get(run_id="r1")
    assert run.status == "active" and run.stage == "ranked" and [s["stage"] for s in run.stages] == ["queued", "baseline", "ranked"]
    assert run.fault_type == "cpu_stress" and run.llm == "claude-haiku" and run.mode == "auto"


@pytest.mark.django_db
def test_terminal_stages_and_out_of_order_events(services: FakeServices) -> None:
    c = bearer(RUNNER_TOKEN)
    c.post("/api/control/events", {"run_id": "r2", "stage": "queued", "detail": {}}, format="json")
    c.post("/api/control/events", {"run_id": "r2", "stage": "record_written", "detail": {"path": "nowhere/x.json"}}, format="json")
    run = LiveRun.objects.get(run_id="r2")
    assert run.status == "done" and run.incident is None  # import failed → still done (spec: finished on the stand)
    bearer(BRAIN_TOKEN).post("/api/control/events", {"run_id": "r2", "stage": "done", "detail": {}}, format="json")  # brain's late event
    run.refresh_from_db()
    assert run.status == "done" and run.stage == "record_written"
    assert [s["stage"] for s in run.stages] == ["queued", "record_written", "done"]
    c.post("/api/control/events", {"run_id": "r2", "stage": "record_written", "detail": {}}, format="json")  # duplicate
    run.refresh_from_db()
    assert len(run.stages) == 3


@pytest.mark.django_db
def test_failed_stage(services: FakeServices) -> None:
    bearer(RUNNER_TOKEN).post("/api/control/events", {"run_id": "r3", "stage": "failed", "detail": {"error": "x"}}, format="json")
    assert LiveRun.objects.get(run_id="r3").status == "failed"


@pytest.mark.django_db
def test_live_view_stale_rule_and_window(services: FakeServices, staff: APIClient, plain_user: APIClient, monkeypatch: pytest.MonkeyPatch) -> None:
    services.reply("GET", "/status", 200, {"active_run": "r5", "active_stage": "detecting"})
    services.reply("GET", "/kill-switch", 200, {"enabled": False, "reason": "", "changed_at": None, "changed_by": None, "env_override": False})
    services.reply("GET", "/budget", 200, {"spent_today_usd": 0.5})
    now = timezone.now()
    LiveRun.objects.create(run_id="old", source="runner", stage="detecting", stages=[], status="active", t_started=now - timedelta(hours=2), t_updated=now - timedelta(minutes=41))
    LiveRun.objects.create(run_id="fresh", source="runner", stage="detecting", stages=[], status="active", t_started=now, t_updated=now)
    LiveRun.objects.create(run_id="done-yesterday", source="runner", stage="record_written", stages=[], status="done", t_started=now - timedelta(days=2), t_updated=now - timedelta(days=2))
    LiveRun.objects.create(run_id="done-today", source="runner", stage="record_written", stages=[], status="done", t_started=now - timedelta(hours=1), t_updated=now - timedelta(hours=1))
    monkeypatch.setattr("apps.control.views.build_snapshot", lambda: {"chaos": [{"kind": "StressChaos", "name": "c", "namespace": "boutique", "target": "cartservice", "phase": "Running", "started": None, "duration": None}]})
    body = staff.get("/api/control/live").json()
    by_id = {r["run_id"]: r for r in body["runs"]}
    assert set(by_id) == {"old", "fresh", "done-today"}
    assert by_id["old"]["status"] == "stale" and by_id["fresh"]["status"] == "active"
    assert body["runner"]["active_run"] == "r5" and body["kill_switch"]["enabled"] is False and body["budget"]["spent_today_usd"] == 0.5
    assert body["chaos_active"][0]["target"] == "cartservice" and body["approvals_pending"] == 0
    plain = plain_user.get("/api/control/live").json()
    assert plain["runner"] is None and plain["kill_switch"] is None and plain["budget"] is None and {r["run_id"] for r in plain["runs"]} == set(by_id)
```

- [ ] **Step 2: Run → FAIL.**

- [ ] **Step 3: Model + migration**

```python
LIVE_STATUSES = [("active", "active"), ("done", "done"), ("failed", "failed")]


class LiveRun(models.Model):
    """A run as seen through stage events (spec §4.1): the only server-side memory of 'what is running now'."""

    run_id = models.CharField(max_length=160, unique=True)
    source = models.CharField(max_length=16)
    experiment_id = models.CharField(max_length=120, blank=True, default="")
    scenario_id = models.CharField(max_length=120, blank=True, default="")
    fault_type = models.CharField(max_length=32, blank=True, default="")
    target = models.CharField(max_length=64, blank=True, default="")
    configuration = models.CharField(max_length=8, blank=True, default="")
    llm = models.CharField(max_length=120, blank=True, default="")
    mode = models.CharField(max_length=16, blank=True, default="")
    stage = models.CharField(max_length=64)
    stages = models.JSONField(default=list)  # [{stage, t, detail, source}]
    t_started = models.DateTimeField()
    t_updated = models.DateTimeField(db_index=True)
    status = models.CharField(max_length=8, choices=LIVE_STATUSES, default="active", db_index=True)
    incident = models.ForeignKey("incidents.Incident", null=True, blank=True, on_delete=models.SET_NULL, related_name="live_runs")

    class Meta:
        ordering = ["-t_updated"]
```
`cd web && CHANNEL_LAYER=memory uv run python manage.py makemigrations control -n liverun`.

- [ ] **Step 4: `live.py`**

```python
STALE_AFTER = timedelta(minutes=40)  # T_max 1800 s (ADR-025) + margin
TERMINAL = {"record_written": "done", "failed": "failed"}
META = ("experiment_id", "scenario_id", "fault_type", "target", "configuration", "llm", "mode")


@transaction.atomic
def record_stage(run_id: str, stage: str, detail: Any, source: str, t: datetime, incident: Incident | None = None) -> LiveRun:
    run, created = LiveRun.objects.select_for_update().get_or_create(run_id=run_id, defaults={"source": source, "stage": stage, "t_started": t, "t_updated": t})
    entry = {"stage": stage, "t": t.isoformat(), "detail": detail, "source": source}
    if not any(e["stage"] == stage and e["detail"] == detail for e in run.stages):  # exact duplicates (retries) are dropped
        run.stages = [*run.stages, entry]
    if isinstance(detail, dict):
        for k in META:
            if not getattr(run, k) and detail.get(k):
                setattr(run, k, str(detail[k]))
    if run.status == "active":  # terminal states never go back to active
        run.stage = stage
        run.status = TERMINAL.get(stage, "active")
    if incident is not None:
        run.incident = incident
    run.t_updated = max(run.t_updated, t)
    run.save()
    return run


def live_state(now: datetime, staff: bool, snapshot_fn: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    window = now - timedelta(hours=24)
    runs = list(LiveRun.objects.filter(Q(status="active") | Q(t_updated__gte=window)))
    rows = []
    for r in runs:
        data = LiveRunSerializer(r).data
        if r.status == "active" and r.t_updated < now - STALE_AFTER:
            data["status"] = "stale"
        rows.append(data)
    out: dict[str, Any] = {"runs": rows, "approvals_pending": Approval.objects.filter(status="pending").count(), "runner": None, "kill_switch": None, "budget": None}
    try:
        out["chaos_active"] = [c for c in snapshot_fn().get("chaos", []) if c.get("phase") != "Finished"]
    except Exception as exc:  # the live page must not die with the cluster
        out["chaos_active"] = []
        out["chaos_error"] = f"{type(exc).__name__}: {exc}"
    if staff:
        for key, fn in (("runner", runner_client().status), ("kill_switch", actuator_client().get_kill_switch), ("budget", brain_client().budget)):
            res = proxy.call(fn)
            out[key] = res.body if isinstance(res, ServiceResponse) and res.ok else {"error": (res.data if isinstance(res, Response) else res.body).get("detail", "unavailable")}
    return out
```
`views.py` imports `from apps.cluster.snapshot import build_snapshot` and passes it as `snapshot_fn`; the test patches `apps.control.views.build_snapshot`, which works because `live_view` reads the name from the views module at call time.

- [ ] **Step 5: Wire `events_view`**: after computing `t` and `result`, call `record_stage(d["run_id"], d["stage"], d["detail"], source, datetime.fromisoformat(t), incident=Incident.objects.filter(run_id=result.get("imported")).first() if result.get("imported") else None)` before `publish(...)`. Add `live_view` (`@api_view(["GET"])`, default `IsAuthenticated`) returning `Response(live_state(timezone.now(), request.user.is_staff, build_snapshot))` and `path("live", views.live_view, name="control-live")`.

- [ ] **Step 6: Run `test_live.py` and `test_control.py` → PASS; `make check` green.** Report done.

---

### Task 9: Now page

**Files:**
- Create: `app/ui/src/pages/Now.tsx`, `app/ui/src/pages/Now.test.tsx`
- Modify: `app/ui/src/api.ts` (`LiveRun`, `LiveState`, `api.live`), `app/ui/src/App.tsx` (route `/now`), `app/ui/src/lib/inject.ts` (export `RUNNER_STAGES`, `BRAIN_STAGES`)

**Interfaces:**
- `LiveRun = { run_id; source; experiment_id; scenario_id; fault_type; target; configuration; llm; mode; stage; stages: Array<{ stage: string; t: string; detail: unknown; source: string }>; t_started; t_updated; status: "active" | "done" | "failed" | "stale"; incident: number | null }`; `LiveState = { runs: LiveRun[]; runner: RunnerStatus | { error: string } | null; kill_switch: KillSwitch | { error: string } | null; approvals_pending: number; chaos_active: ChaosObject[]; chaos_error?: string; budget: Record<string, unknown> | { error: string } | null }`; `api.live: () => request<LiveState>("/api/control/live")`.
- `RUNNER_STAGES = ["queued","baseline","injected","detecting","detected","ranked","remediating","cleanup","record_written"]`, `BRAIN_STAGES = ["slo_before","deciding","policy","awaiting_approval","acting","verifying","rollback","done"]`; the stepper shows runner stages and, while `remediating`, expands the brain sub-steps inline.

- [ ] **Step 1: Failing tests `Now.test.tsx`** with `mockFetch` on `/api/control/live` (+ `/api/control/approvals` for the sidebar hook if rendered): (a) empty runs → text "The stand is quiet" and "runner idle"; (b) one active run at `awaiting_approval` with `approvals_pending: 1` → button "Open approval" linking to `/approvals?run_id=<run_id>`, stepper has `aria-current="step"` on "Awaiting approval"; (c) a `stale` run shows pill "stale"; (d) `FakeWebSocket.emit({ kind: "incident.stage", run_id, stage: "acting", detail: { action: "restart_pod" }, source: "brain", t })` moves `aria-current` to "Executing the action" and shows "restart_pod" in the detail line without a refetch (assert fetch call count unchanged); (e) a `done` run appears under "Recently finished" as a link to `/incidents/<run_id>`.

- [ ] **Step 2: Run → FAIL.**

- [ ] **Step 3: Implement** — query `["live"]` every 5 s with `markFresh("/now", q.dataUpdatedAt)` in a `useEffect` on `q.dataUpdatedAt`; `useLiveEvents` patching: on `incident.stage` → `qc.setQueryData<LiveState>(["live"], prev => patch run (append stage, set `stage`, terminal status) or insert a new active run)`; on `approval.*` / `kill_switch.changed` → `invalidateQueries(["live"])`. Status strip = 5 `StatCard`s (Runner, Kill switch (`KillSwitchToggle` for staff; text "n/a" for non-staff), Pending approvals → `/approvals`, Active chaos → `/cluster?tab=issues`, Budget: `spent_today_usd` / `spent_total_usd` formatted `usd`). Run cards: header `run_id` (mono) + `SeverityPill`-style status; meta line `fault_type → target · configuration · llm · mode`; `StageStepper stages={RUNNER_STAGES} current=...` with brain stages inserted after `remediating` when the last stage ∈ BRAIN_STAGES; "in this stage for" `rel()`/`useNow`; detail line from the last stage's `detail` (`top3.join(" › ")`, `action`, `passed`/`verdict`, else `compact(detail)` truncated to 120 chars); `awaiting_approval` → `Button asChild` link. Recently finished: `Table` with run_id link, status, fault→target, finished `hms(t_updated)`.

- [ ] **Step 4: Route** `<Route path="/now" element={<NowPage />} />`.
- [ ] **Step 5: Run → PASS; `make ui-check` green.** Report done.

---

### Task 10: Incidents archive redesign and IncidentDetail re-theme

**Files:**
- Modify: `app/ui/src/pages/Incidents.tsx`, `app/ui/src/pages/IncidentDetail.tsx` (header only), `app/ui/src/api.ts` (no new endpoints)
- Create: `app/ui/src/pages/Incidents.test.tsx`

**Interfaces:**
- Consumes: `api.incidents`, `api.experiments`. Exact keys (`api.ts:234-261`, `rcagent_core.metrics.summarize`): `ExperimentSummary.n`, `metrics.overall.ac1` (number 0–1), `remediation: RemediationRow[]` with `configuration`, `llm`, `n`, `recovered`, `recovery_defined`, `recovered_share`, `mttr_median_s`.

- [ ] **Step 1: Failing tests**: (a) without `experiment_id` in the URL no KPI row (`queryByText(/AC@1/)` null); (b) with `?experiment_id=stage3-matrix` and a mocked `/api/experiments` body containing that id → KPI row shows "AC@1" and the recovered share; (c) filter chips: `?fault_type=cpu_stress` renders a chip "fault_type: cpu_stress" with a clear button that removes the param; (d) a row renders `llm`, `trigger` + latency "219 s", rank "1", MTTR, cost `usd`.

- [ ] **Step 2: Run → FAIL.**
- [ ] **Step 3: Implement** per spec §4.3: KPI row of 4 `StatCard`s (Incidents = `n`; Recovered share = `Σ recovered / Σ recovery_defined` over `remediation` rows ("—" when the denominator is 0); Median MTTR = `mttr_median_s` of the `full` configuration row when present, else "—" with hint "full method only"; AC@1 = `metrics.overall.ac1` formatted `pct(v, 1)`). Filters: add `llm` and `scenario_id` `Select`s (options from the current page's distinct values + the URL value); chips row under the `FilterBar`. Table columns per spec; row density `h-9`; `tabular-nums` on numeric cells. `IncidentDetail`: wrap the existing header in a `Card` with four `StatCard`s (status, rank of truth, MTTR, cost) above the tabs; no logic changes.
- [ ] **Step 4: Run → PASS; `make ui-check` green.** Report done.

---

### Task 11: Style guide, ARCHITECTURE, ADR-028, STATUS, visual verification

**Files:**
- Move: `FRONTEND_STYLE_GUIDE.md` → `FRONTEND_STYLE_GUIDE_netcrm_2026-10-12.md`; Create: new `FRONTEND_STYLE_GUIDE.md`
- Modify: `docs/ARCHITECTURE.md` §12 (and the component table row `ui` at line 59), `docs/DECISIONS.md` (append ADR-028), `docs/STATUS.md` (new section "UI-редизайн, кластер, Now — 12.10.2026" + «Чекає на Дмитра»: коміт)

- [ ] **Step 1: Style guide** (English, ~250 lines): stack table (current versions from `package.json`); token table (both themes, from Task 1 final values) with contrast ratios measured in Task 1 step 7; density rules; primitives catalogue with props and when to use (`RingStat` single KPI vs `StatCard`, `CapacityBar`, `SeverityPill` vs `StateBadge`, `Freshness`, `SectionTabs`, `IssueList`, `StageStepper`); status semantics (keep `statusColors.ts` table); page layout rules (header 56 px, content max 1440 px, grid 12 col, card gap 16 px); do/don't (no colour-only status, no shadows in dark, tabular numbers, `—` for unknown, labels in text next to rings); accessibility checklist (4.5:1, focus ring, reduced motion, 44 px targets on mobile, `role=status` for live counters).
- [ ] **Step 2: ARCHITECTURE §12** (Ukrainian): нові маршрути (`/now`, `/cluster`), групи сайдбара, `LiveRun` (поля, правило stale 40 хв, що подія `record_written` з невдалим імпортом усе одно закриває run), `/api/cluster/snapshot` (схема коротко, колектори, часткова видимість), `/api/control/live`, `CLUSTER_SOURCE`, фікстури. Оновити рядок таблиці компонентів (React 19, нові сторінки).
- [ ] **Step 3: ADR-028** (Ukrainian) «Fixture-режим control plane»: контекст (кластер зупинений у простої, UI потребує даних; скріншоти в дисертацію), варіанти A/B/C з обговорення 12.10.2026, рішення — A з синтетичною фікстурою (рішення Дмитра: не знімати з живого кластера), наслідки (позначка `source: "fixture"` в API і бейдж в UI; дані в `app/web/fixtures/`, не в `results/`; генератор детермінований, seed 42; ніколи не використовувати фікстуру для чисел у звітах).
- [ ] **Step 4: Visual verification** — add `.claude/launch.json` entries if absent: `web-fixture` = `make web-dev` with env `CLUSTER_SOURCE=fixture` (port 8000) and `ui` = `npm run dev` in `app/ui` (port 5173). Open `http://localhost:5173` in the in-app browser (login with the dev superuser from `web-migrate`/`.env`, never type credentials from elsewhere), visit `/cluster` (all four tabs), `/now`, `/incidents`, `/`; `resize_window` 1440, 1024, `mobile`; toggle light; `read_console_messages` → no errors. Save screenshots to `results/raw/ui/2026-10-12/` only as PNGs of the UI (no measured numbers claimed) — or to the scratchpad if Dmytro prefers; attach them in the task report.
- [ ] **Step 5: STATUS.md** section + reminder to copy `docs/` to the Claude project; list of files for the commit (explicit paths, no `git add -A`): `app/ui/src/**`, `app/ui/index.html`, `app/web/apps/cluster/**`, `app/web/apps/control/**`, `app/web/fixtures/*.json`, `app/web/scripts/make_cluster_fixture.py`, `app/web/tests/test_cluster.py`, `app/web/tests/test_live.py`, `app/web/tests/conftest.py`, `app/web/control/settings.py`, `app/Makefile`, `FRONTEND_STYLE_GUIDE*.md`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md`, `docs/STATUS.md`, `docs/superpowers/specs/2026-10-12-*.md`, `docs/plans/2026-10-12-ui-redesign.md`.
- [ ] **Step 6: `make check` + `make ui-check` green.** Report done.
