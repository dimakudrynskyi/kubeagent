import { useNow } from "../../lib/useNow";
import { cn } from "../../lib/utils";

/** Age of the last data point: Fresh within `staleAfterS`, Stale beyond it, Unavailable without data. */
export function Freshness({ t, staleAfterS = 30, unavailable = false }: { t: string | null; staleAfterS?: number; unavailable?: boolean }) {
  const now = useNow(1000);
  const ts = t === null ? NaN : Date.parse(t);
  const missing = unavailable || !Number.isFinite(ts);
  const stale = !missing && (now - ts) / 1000 > staleAfterS;
  const [text, dot, color] = missing ? ["Unavailable", "bg-neutral-400", "text-muted-foreground"] : stale ? ["Stale", "bg-warning", "text-warning-text"] : ["Fresh", "bg-success", "text-success-text"];
  return (
    <span role="status" className={cn("inline-flex items-center gap-1.5 text-xs font-medium", color)}>
      <span className={cn("size-1.5 rounded-full", dot)} aria-hidden />
      {text}
    </span>
  );
}
