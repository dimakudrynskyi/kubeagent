/** Flat path → JSON value map of a config object (arrays are leaves, so `allowed.cpu_stress` diffs as one value). */
export function flatten(value: unknown, prefix = "", out: Map<string, string> = new Map()): Map<string, string> {
  if (value && typeof value === "object" && !Array.isArray(value) && Object.keys(value).length > 0) {
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) flatten(v, prefix ? `${prefix}.${k}` : k, out);
  } else {
    out.set(prefix || "(root)", JSON.stringify(value));
  }
  return out;
}

export type DiffRow = { path: string; kind: "added" | "removed" | "changed"; from?: string; to?: string };

/** Leaf-level differences from `a` to `b`, sorted by path. */
export function diffConfigs(a: unknown, b: unknown): DiffRow[] {
  const fa = flatten(a);
  const fb = flatten(b);
  const rows: DiffRow[] = [];
  for (const path of [...new Set([...fa.keys(), ...fb.keys()])].sort()) {
    const from = fa.get(path);
    const to = fb.get(path);
    if (from === to) continue;
    rows.push({ path, kind: from === undefined ? "added" : to === undefined ? "removed" : "changed", from, to });
  }
  return rows;
}
