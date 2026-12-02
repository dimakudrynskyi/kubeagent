/** Toasts (§16.1): bottom-right, variants default / success / destructive, auto-dismiss 5 s with a
 * progress bar, slide-in from the right. A module-level store (no provider): `toast(...)` works from
 * any mutation callback; `<Toaster />` (mounted once by the app shell) renders the queue. */
import { CircleAlert, CircleCheck, Info, X } from "lucide-react";
import { useSyncExternalStore } from "react";
import { cn } from "../../lib/utils";

export type ToastVariant = "default" | "success" | "destructive";
export type ToastInput = { title: string; description?: React.ReactNode; variant?: ToastVariant; duration?: number };
type ToastItem = Required<Pick<ToastInput, "title" | "variant" | "duration">> & { id: number; description?: React.ReactNode; leaving: boolean };

const DEFAULT_MS = 5000;
const EXIT_MS = 200;
const MAX = 5;

let items: ToastItem[] = [];
let nextId = 1;
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

export function dismissToast(id: number) {
  if (!items.some((t) => t.id === id && !t.leaving)) return;
  items = items.map((t) => (t.id === id ? { ...t, leaving: true } : t));
  emit();
  setTimeout(() => {
    items = items.filter((t) => t.id !== id);
    emit();
  }, EXIT_MS);
}

export function toast({ title, description, variant = "default", duration = DEFAULT_MS }: ToastInput): number {
  const id = nextId++;
  items = [...items, { id, title, description, variant, duration, leaving: false }].slice(-MAX);
  emit();
  setTimeout(() => dismissToast(id), duration);
  return id;
}

export const useToast = () => ({ toast, dismiss: dismissToast });

function useToasts(): ToastItem[] {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => items,
    () => items,
  );
}

const ICON = { default: Info, success: CircleCheck, destructive: CircleAlert } as const;
const ICON_CLASS = { default: "text-info", success: "text-success", destructive: "text-destructive" } as const;
const BAR_CLASS = { default: "bg-info", success: "bg-success", destructive: "bg-destructive" } as const;

export function Toaster() {
  const list = useToasts();
  return (
    <section aria-label="Notifications" className="pointer-events-none fixed right-4 bottom-4 z-[var(--z-toast)] flex w-[min(380px,calc(100vw-2rem))] flex-col gap-2">
      {list.map((t) => {
        const Icon = ICON[t.variant];
        return (
          <div
            key={t.id}
            role="status"
            aria-live={t.variant === "destructive" ? "assertive" : "polite"}
            className={cn(
              "pointer-events-auto relative flex items-start gap-3 overflow-hidden rounded-lg border bg-popover p-4 pr-9 text-popover-foreground shadow-lg",
              t.variant === "destructive" ? "border-destructive/40" : t.variant === "success" ? "border-success/40" : "border-border",
              t.leaving ? "animate-toast-out" : "animate-toast-in",
            )}
          >
            <Icon className={cn("mt-0.5 size-4 shrink-0", ICON_CLASS[t.variant])} aria-hidden />
            <div className="min-w-0 flex-1">
              <p className="text-sm font-semibold">{t.title}</p>
              {t.description && <div className="mt-0.5 text-sm break-words text-muted-foreground">{t.description}</div>}
            </div>
            <button type="button" onClick={() => dismissToast(t.id)} className="absolute top-3 right-3 cursor-pointer rounded-sm p-0.5 text-muted-foreground hover:text-foreground" aria-label="Dismiss notification">
              <X className="size-4" aria-hidden />
            </button>
            <span className={cn("absolute bottom-0 left-0 h-0.5 animate-toast-progress opacity-60", BAR_CLASS[t.variant])} style={{ animationDuration: `${t.duration}ms` }} />
          </div>
        );
      })}
    </section>
  );
}
