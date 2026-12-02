import { ChevronDown } from "lucide-react";
import { forwardRef } from "react";
import { cn } from "../../lib/utils";
import { fieldClass } from "./input";

/** Styled native <select> (§9.9 trigger look). Native on purpose: keeps optgroups, form semantics,
 * keyboard/screen-reader behaviour of the platform and the existing `combobox`/`option` test queries. */
export const Select = forwardRef<HTMLSelectElement, React.SelectHTMLAttributes<HTMLSelectElement> & { wrapperClassName?: string }>(
  ({ className, wrapperClassName, children, ...props }, ref) => (
    <div className={cn("relative min-w-0", wrapperClassName)}>
      <select ref={ref} className={cn(fieldClass, "h-9 cursor-pointer appearance-none py-1 pr-8", className)} {...props}>
        {children}
      </select>
      <ChevronDown aria-hidden className="pointer-events-none absolute top-1/2 right-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
    </div>
  ),
);
Select.displayName = "Select";
