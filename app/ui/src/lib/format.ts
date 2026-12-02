/** Display helpers. Times are shown in UTC (like the run records and results/). */

export const hms = (iso?: string | null) => (iso ? iso.slice(11, 19) : "–");
export const dateTime = (iso?: string | null) => (iso ? `${iso.slice(0, 10)} ${iso.slice(11, 19)}` : "–");

/** Seconds from `t0` to `iso` as "+N s", or "–". */
export function rel(t0: string | null | undefined, iso: string | null | undefined): string {
  if (!t0 || !iso) return "–";
  const d = (Date.parse(iso) - Date.parse(t0)) / 1000;
  return `${d >= 0 ? "+" : "−"}${Math.abs(d).toFixed(0)} s`;
}

export const usd = (v?: number | null) => (v == null ? "–" : `$${v < 0.01 && v > 0 ? v.toFixed(4) : v.toFixed(3)}`);
export const pct = (v?: number | null, digits = 2) => (v == null ? "–" : `${(v * 100).toFixed(digits)} %`);
export const ms = (v?: number | null) => (v == null ? "–" : v >= 10_000 ? `${(v / 1000).toFixed(1)} s` : `${v.toFixed(0)} ms`);
export const num = (v?: number | null) => (v == null ? "–" : v.toLocaleString("en-US"));

/** Compact one-line JSON for args/params cells. */
export const compact = (v: unknown) => (v == null ? "–" : typeof v === "string" ? v : JSON.stringify(v));

/** "mm:ss" until `iso` from `now` (ms), "expired" when past. */
export function countdown(iso: string, now: number): string {
  const s = Math.floor((Date.parse(iso) - now) / 1000);
  if (s <= 0) return "expired";
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

/** A run id alone may exist in several experiments (re-ranked copies), so the link names the experiment. */
export const incidentPath = (i: { run_id: string; experiment_id?: string | null }, tab?: string) => {
  const q = new URLSearchParams();
  if (i.experiment_id) q.set("experiment", i.experiment_id);
  if (tab) q.set("tab", tab);
  const s = q.toString();
  return `/incidents/${encodeURIComponent(i.run_id)}${s ? `?${s}` : ""}`;
};
