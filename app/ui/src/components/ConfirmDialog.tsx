import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from "./ui/dialog";

type Props = {
  open: boolean;
  title: string;
  children?: React.ReactNode;
  confirmLabel?: string;
  tone?: "danger" | "default";
  busy?: boolean;
  confirmDisabled?: boolean;
  error?: string | null;
  onConfirm: () => void;
  onCancel: () => void;
};

/** Modal confirmation for state-changing actions (inject, cleanup, kill switch); Radix Dialog handles
 * focus trap, Escape, outside click and aria wiring. */
export function ConfirmDialog({ open, title, children, confirmLabel = "Confirm", tone = "default", busy, confirmDisabled, error, onConfirm, onCancel }: Props) {
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onCancel()}>
      <DialogContent aria-describedby={undefined}>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
        </DialogHeader>
        <div className="flex flex-col gap-3 text-sm">{children}</div>
        {error && <p className="text-sm text-destructive-text">{error}</p>}
        <DialogFooter>
          <Button variant="outline" onClick={onCancel}>
            Cancel
          </Button>
          <Button variant={tone === "danger" ? "destructive" : "default"} disabled={busy || confirmDisabled} onClick={onConfirm}>
            {busy ? "Working…" : confirmLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
