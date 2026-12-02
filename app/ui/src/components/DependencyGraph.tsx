import { Background, type Edge, type Node, ReactFlow } from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useTheme } from "../theme/theme";

type Props = { nodes: string[]; edges: Array<{ parent: string; child: string; calls: number }>; degraded: Set<string> };

/** Simple layered layout: callers above callees, left-to-right by name. */
export function DependencyGraph({ nodes, edges, degraded }: Props) {
  const { theme } = useTheme();
  const depth = new Map<string, number>();
  const callers = new Map<string, Set<string>>();
  for (const e of edges) {
    if (!callers.has(e.child)) callers.set(e.child, new Set());
    callers.get(e.child)!.add(e.parent);
  }
  const rank = (n: string, seen = new Set<string>()): number => {
    if (depth.has(n)) return depth.get(n)!;
    if (seen.has(n)) return 0;
    seen.add(n);
    const parents = [...(callers.get(n) ?? [])].filter((p) => p !== n);
    const d = parents.length ? 1 + Math.max(...parents.map((p) => rank(p, seen))) : 0;
    depth.set(n, d);
    return d;
  };
  nodes.forEach((n) => rank(n));
  const byDepth = new Map<number, string[]>();
  for (const n of nodes) {
    const d = depth.get(n) ?? 0;
    if (!byDepth.has(d)) byDepth.set(d, []);
    byDepth.get(d)!.push(n);
  }
  const rfNodes: Node[] = [];
  for (const [d, names] of byDepth) {
    names.sort().forEach((n, i) =>
      rfNodes.push({
        id: n,
        position: { x: 40 + i * 190, y: 40 + d * 110 },
        data: { label: n },
        style: {
          fontSize: 12,
          fontFamily: "var(--font-mono)",
          padding: 6,
          borderRadius: "var(--radius-md)",
          background: degraded.has(n) ? "var(--destructive-bg)" : "var(--card)",
          color: degraded.has(n) ? "var(--destructive-text)" : "var(--card-foreground)",
          borderColor: degraded.has(n) ? "var(--destructive)" : "var(--border)",
          borderWidth: degraded.has(n) ? 2 : 1,
          boxShadow: "var(--elevation-xs)",
        },
      }),
    );
  }
  const rfEdges: Edge[] = edges
    .filter((e) => e.parent !== e.child)
    .map((e) => ({ id: `${e.parent}->${e.child}`, source: e.parent, target: e.child, label: String(e.calls), style: { strokeWidth: 1, stroke: "var(--muted-foreground)" } }));

  return (
    <div className="h-96 overflow-hidden rounded-lg border border-border bg-background">
      <ReactFlow nodes={rfNodes} edges={rfEdges} fitView proOptions={{ hideAttribution: true }} nodesDraggable={false} colorMode={theme}>
        <Background />
      </ReactFlow>
    </div>
  );
}
