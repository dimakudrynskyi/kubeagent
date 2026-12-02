import { ArrowRight, GitCompare, Pencil, Power } from "lucide-react";
import { useState } from "react";
import type { ConfigVersion } from "../api";
import { diffConfigs } from "../lib/diff";
import { dateTime } from "../lib/format";
import { statusVariant } from "../lib/statusColors";
import { redact } from "../lib/secrets";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";
import { Button } from "./ui/button";
import { Select } from "./ui/select";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "./ui/table";

type Props = {
  versions: ConfigVersion[]; // newest first
  selected: number | null;
  onSelect: (version: number) => void;
  onActivate: (version: number) => void;
  activating: boolean;
  canActivate?: boolean;
};

export function ConfigDiff({ from, to }: { from: ConfigVersion | undefined; to: ConfigVersion | undefined }) {
  if (!from || !to) return <p className="text-xs text-muted-foreground">Pick two versions.</p>;
  const rows = diffConfigs(redact(from.data), redact(to.data));
  if (!rows.length) return <p className="text-xs text-muted-foreground">v{from.version} and v{to.version} are identical.</p>;
  return (
    <div className="overflow-x-auto rounded-lg border border-border">
      <table className="w-full text-xs">
        <thead className="bg-muted/60 text-left text-muted-foreground">
          <tr>
            <th className="px-3 py-1.5 font-medium">path</th>
            <th className="px-3 py-1.5 font-medium">v{from.version}</th>
            <th className="px-3 py-1.5 font-medium">v{to.version}</th>
          </tr>
        </thead>
        <tbody className="font-mono">
          {rows.map((r) => (
            <tr key={r.path} className="border-t border-border align-top">
              <td className="px-3 py-1">{r.path}</td>
              <td className={cn("px-3 py-1 break-all", r.kind !== "added" && "bg-destructive-bg text-destructive-text")}>{r.from ?? "—"}</td>
              <td className={cn("px-3 py-1 break-all", r.kind !== "removed" && "bg-success-bg text-success-text")}>{r.to ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function VersionHistory({ versions, selected, onSelect, onActivate, activating, canActivate = true }: Props) {
  const [from, setFrom] = useState<number | null>(null);
  const [to, setTo] = useState<number | null>(null);
  const byVersion = new Map(versions.map((v) => [v.version, v]));
  const toV = to ?? selected ?? versions[0]?.version ?? null;
  const prev = versions.find((v) => toV != null && v.version < toV)?.version ?? null;
  const fromV = from ?? prev;

  return (
    <div className="flex flex-col gap-4">
      <Table>
        <TableHeader>
          <TableRow className="hover:bg-transparent">
            <TableHead>version</TableHead>
            <TableHead>created (UTC)</TableHead>
            <TableHead>by</TableHead>
            <TableHead>comment</TableHead>
            <TableHead />
          </TableRow>
        </TableHeader>
        <TableBody>
          {versions.map((v) => (
            <TableRow key={v.version} className={cn(v.version === selected && "bg-primary-bg hover:bg-primary-bg")} aria-current={v.version === selected || undefined}>
              <TableCell className="whitespace-nowrap">
                <span className="font-medium">v{v.version}</span> {v.is_active && <Badge variant={statusVariant("active")}>active</Badge>}
              </TableCell>
              <TableCell className="whitespace-nowrap tabular-nums">{dateTime(v.created_at)}</TableCell>
              <TableCell>{v.created_by ?? "–"}</TableCell>
              <TableCell className="text-xs">{v.comment || "–"}</TableCell>
              <TableCell>
                <div className="flex justify-end gap-1">
                  <Button variant="ghost" size="xs" onClick={() => onSelect(v.version)}>
                    <Pencil aria-hidden />
                    edit from this
                  </Button>
                  <Button
                    variant="ghost"
                    size="xs"
                    onClick={() => {
                      setTo(v.version);
                      setFrom(versions.find((x) => x.version < v.version)?.version ?? null);
                    }}
                  >
                    <GitCompare aria-hidden />
                    diff vs previous
                  </Button>
                  {!v.is_active && canActivate && (
                    <Button variant="outline" size="xs" disabled={activating} onClick={() => onActivate(v.version)}>
                      <Power aria-hidden />
                      activate
                    </Button>
                  )}
                </div>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>

      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="font-medium">Diff</span>
          <Select className="h-8 w-28" value={fromV ?? ""} onChange={(e) => setFrom(Number(e.target.value))} aria-label="diff from">
            <option value="" disabled>
              from
            </option>
            {versions.map((v) => (
              <option key={v.version} value={v.version}>
                v{v.version}
              </option>
            ))}
          </Select>
          <ArrowRight aria-hidden className="size-4 text-muted-foreground" />
          <Select className="h-8 w-28" value={toV ?? ""} onChange={(e) => setTo(Number(e.target.value))} aria-label="diff to">
            {versions.map((v) => (
              <option key={v.version} value={v.version}>
                v{v.version}
              </option>
            ))}
          </Select>
        </div>
        <ConfigDiff from={fromV != null ? byVersion.get(fromV) : undefined} to={toV != null ? byVersion.get(toV) : undefined} />
      </div>
    </div>
  );
}
