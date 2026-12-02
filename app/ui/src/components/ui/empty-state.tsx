import { Inbox, type LucideIcon } from "lucide-react";
import { cn } from "../../lib/utils";

/** Empty state (§16.4): icon + title + description + optional action; dashed border on a dot pattern. */
export function EmptyState({
  icon: Icon = Inbox,
  title,
  description,
  action,
  compact = false,
  className,
}: {
  icon?: LucideIcon;
  title: React.ReactNode;
  description?: React.ReactNode;
  action?: React.ReactNode;
  compact?: boolean;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-border pattern-dots text-center",
        compact ? "px-4 py-6" : "px-6 py-12",
        className,
      )}
    >
      <span className={cn("flex items-center justify-center rounded-full border border-border bg-card text-muted-foreground shadow-xs", compact ? "size-8" : "size-11")}>
        <Icon className={compact ? "size-4" : "size-5"} aria-hidden />
      </span>
      <p className={cn("font-medium", compact ? "text-sm" : "text-md")}>{title}</p>
      {description && <p className="max-w-md text-sm text-muted-foreground">{description}</p>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  );
}
