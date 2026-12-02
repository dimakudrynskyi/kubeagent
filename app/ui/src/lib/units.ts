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
