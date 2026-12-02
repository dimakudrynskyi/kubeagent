/** Incident timeline from a run record: inject → detect → change estimate → actions → cleanup. */
export function Timeline({ record }: { record: Record<string, any> }) {
  const t0 = record.ground_truth?.t_inject ? Date.parse(record.ground_truth.t_inject) : null;
  const rel = (iso?: string | null) => (t0 && iso ? `+${((Date.parse(iso) - t0) / 1000).toFixed(0)} s` : "–");
  const rows: Array<[string, string, string]> = [
    ["baseline", record.baseline ? `${record.baseline.t_from.slice(11, 19)} → ${record.baseline.t_to.slice(11, 19)}` : "–", record.baseline ? `frontend p99 ${record.baseline.p99_ms.frontend?.toFixed(1)} ms` : ""],
    ["inject", record.ground_truth?.t_inject?.slice(11, 19) ?? "–", record.ground_truth?.chaos_object ?? `deployment revision ${record.ground_truth?.deployment_revision_before ?? "?"} → patched`],
    ["change estimate", rel(record.detection?.t_change_estimate), record.detection?.t_change_estimate?.slice(11, 19) ?? ""],
    ["detect", rel(record.detection?.t_detect), `${record.detection?.trigger ?? "–"}${record.detection?.bocpd_index != null ? ` (BOCPD row ${record.detection.bocpd_index})` : ""}`],
    ...(record.fault_events ?? []).map((e: any): [string, string, string] => [`keeper: ${e.kind}`, rel(e.t), e.chaos_object ?? (e.new ? `new pods ${e.new.join(", ")}` : e.error ?? "")]),
    ...(record.actions ?? []).map((a: any, i: number): [string, string, string] => [`action ${i + 1}`, rel(a.t_requested), `${a.action} ${a.target} → ${a.state}`]),
    ["cleanup", rel(record.cleanup?.t_start), record.cleanup?.healthy_after_s != null ? `healthy after ${record.cleanup.healthy_after_s.toFixed(0)} s` : (record.cleanup?.notes ?? []).join("; ")],
  ];
  return (
    <ol className="grid gap-1.5 text-sm">
      {rows.map(([label, when, detail]) => (
        <li key={label + when} className="grid grid-cols-[9rem_6rem_1fr] items-baseline gap-3">
          <span className="text-muted-foreground">{label}</span>
          <span className="tabular-nums">{when}</span>
          <span className="font-mono text-xs break-all">{detail}</span>
        </li>
      ))}
    </ol>
  );
}
