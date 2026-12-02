import * as LabelPrimitive from "@radix-ui/react-label";
import { forwardRef } from "react";
import { cn } from "../../lib/utils";

export const Label = forwardRef<React.ComponentRef<typeof LabelPrimitive.Root>, React.ComponentPropsWithoutRef<typeof LabelPrimitive.Root>>(({ className, ...props }, ref) => (
  <LabelPrimitive.Root ref={ref} className={cn("text-xs font-medium text-muted-foreground select-none", className)} {...props} />
));
Label.displayName = "Label";

/** Field wrapper (§9.5). Wraps the control in the <label>, so the control is named by `label`. */
export function FormField({ label, required, error, hint, className, children }: { label: React.ReactNode; required?: boolean; error?: string | null; hint?: React.ReactNode; className?: string; children: React.ReactNode }) {
  return (
    <label className={cn("flex flex-col gap-1.5", className)}>
      <span className="text-xs font-medium text-muted-foreground">
        {label}
        {required && <span className="ml-0.5 text-destructive">*</span>}
      </span>
      {children}
      {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
      {error && <span className="text-xs text-destructive-text">{error}</span>}
    </label>
  );
}
