import { RefreshCw, RotateCcw } from "lucide-react";
import { cn } from "../../lib/utils";
import { Button } from "./button";

/** Filter row (§10.4): fields, then Reset + Refresh on the right. */
export function FilterBar({ children, onReset, onRefresh, refreshing, canReset = true, className }: { children: React.ReactNode; onReset?: () => void; onRefresh?: () => void; refreshing?: boolean; canReset?: boolean; className?: string }) {
  return (
    <div className={cn("flex flex-wrap items-end gap-2", className)}>
      {children}
      {(onReset || onRefresh) && (
        <div className="ml-auto flex items-center gap-2">
          {onReset && (
            <Button variant="ghost" size="sm" onClick={onReset} disabled={!canReset}>
              <RotateCcw aria-hidden />
              Reset
            </Button>
          )}
          {onRefresh && (
            <Button variant="outline" size="sm" onClick={onRefresh} aria-label="Refresh">
              <RefreshCw aria-hidden className={cn(refreshing && "animate-spin")} />
              Refresh
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
