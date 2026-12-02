import { cva, type VariantProps } from "class-variance-authority";
import { CircleAlert, CircleCheck, Info, TriangleAlert, type LucideIcon } from "lucide-react";
import { cn } from "../../lib/utils";

const alertVariants = cva("flex items-start gap-3 rounded-lg border px-4 py-3 text-sm [&>svg]:mt-0.5 [&>svg]:size-4 [&>svg]:shrink-0", {
  variants: {
    variant: {
      info: "border-info/30 bg-info-bg text-foreground [&>svg]:text-info",
      success: "border-success/30 bg-success-bg text-foreground [&>svg]:text-success",
      warning: "border-warning/30 bg-warning-bg text-foreground [&>svg]:text-warning",
      destructive: "border-destructive/30 bg-destructive-bg text-destructive-text [&>svg]:text-destructive",
    },
  },
  defaultVariants: { variant: "info" },
});

const ICONS: Record<string, LucideIcon> = { info: Info, success: CircleCheck, warning: TriangleAlert, destructive: CircleAlert };

/** Inline callout (tinted, semantic). Not role="alert": the kill-switch banner owns that role. */
export function Callout({ variant = "info", icon, className, children }: VariantProps<typeof alertVariants> & { icon?: LucideIcon; className?: string; children: React.ReactNode }) {
  const Icon = icon ?? ICONS[variant ?? "info"];
  return (
    <div className={cn(alertVariants({ variant }), className)}>
      <Icon aria-hidden />
      <div className="min-w-0 flex-1">{children}</div>
    </div>
  );
}
