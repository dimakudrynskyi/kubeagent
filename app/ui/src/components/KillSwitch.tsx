import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Power, ShieldAlert } from "lucide-react";
import { useState } from "react";
import { api, errorText, type KillSwitch } from "../api";
import { useLiveEvents } from "../events";
import { dateTime } from "../lib/format";
import { useIsStaff } from "../lib/me";
import { cn } from "../lib/utils";
import { ConfirmDialog } from "./ConfirmDialog";
import { Button } from "./ui/button";
import { Textarea } from "./ui/input";
import { toast } from "./ui/toast";
import { Tooltip } from "./ui/tooltip";

const KEY = ["kill-switch"];

/** Actuator kill switch state; patched live by `kill_switch.changed` events (staff only: the API is staff-only). */
export function useKillSwitch() {
  const staff = useIsStaff();
  const qc = useQueryClient();
  useLiveEvents((e) => {
    if (e.kind === "kill_switch.changed") qc.setQueryData<KillSwitch>(KEY, e.kill_switch);
  });
  return useQuery({ queryKey: KEY, queryFn: api.killSwitch, enabled: staff, refetchInterval: 30_000, retry: false });
}

const who = (k: KillSwitch) => [k.changed_by && `by ${k.changed_by}`, k.changed_at && `at ${dateTime(k.changed_at)} UTC`].filter(Boolean).join(" ");

export function KillSwitchBanner() {
  const q = useKillSwitch();
  const k = q.data;
  if (!k?.enabled) return null;
  return (
    <div role="alert" className="flex items-start gap-3 border-b border-destructive bg-destructive px-6 py-2.5 text-sm text-destructive-foreground shadow-sm">
      <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
      <p className="min-w-0 flex-1">
        <span className="font-semibold">Kill switch is ON</span> — the actuator refuses every action.
        {k.reason && <> Reason: {k.reason}.</>} {who(k)}
        {k.env_override && <span className="ml-2 rounded-sm bg-black/25 px-1.5 py-0.5 text-xs font-medium">forced by env KILL_SWITCH=1</span>}
      </p>
    </div>
  );
}

/** Header toggle; every change needs a reason (recorded with the staff user by the actuator). */
export function KillSwitchToggle() {
  const q = useKillSwitch();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const k = q.data;
  const m = useMutation({
    mutationFn: (enabled: boolean) => api.setKillSwitch(enabled, reason.trim()),
    onSuccess: (data) => {
      qc.setQueryData(KEY, data);
      setOpen(false);
      setReason("");
      toast({
        title: data.enabled ? "Kill switch enabled" : "Kill switch disabled",
        description: data.enabled ? "The actuator refuses every action." : "The actuator accepts actions again.",
        variant: data.enabled ? "destructive" : "success",
      });
    },
    onError: (e) => toast({ title: "Kill switch not changed", description: errorText(e), variant: "destructive" }),
  });
  if (q.isError)
    return (
      <Tooltip content={errorText(q.error)}>
        <span tabIndex={0} className="text-xs text-destructive-text">
          kill switch: unavailable
        </span>
      </Tooltip>
    );
  if (!k) return null;
  const target = !k.enabled;
  return (
    <>
      <Tooltip content={k.changed_at ? `${k.reason || "no reason"} — ${who(k)}` : "never changed"} side="bottom">
        <Button
          size="sm"
          variant={k.enabled ? "destructive" : "outline"}
          onClick={() => {
            m.reset();
            setOpen(true);
          }}
          className={cn(!k.enabled && "text-muted-foreground")}
        >
          <Power aria-hidden />
          kill switch: {k.enabled ? "ON" : "off"}
        </Button>
      </Tooltip>
      <ConfirmDialog
        open={open}
        title={target ? "Enable the kill switch" : "Disable the kill switch"}
        confirmLabel={target ? "Enable" : "Disable"}
        tone={target ? "danger" : "default"}
        busy={m.isPending}
        confirmDisabled={!reason.trim() || (!target && k.env_override)}
        error={m.isError ? errorText(m.error) : null}
        onConfirm={() => m.mutate(target)}
        onCancel={() => setOpen(false)}
      >
        <p>
          {target
            ? "The actuator will refuse every new action and stop multi-step actions between steps. Running incidents escalate."
            : "The actuator will accept actions again (from the next request)."}
        </p>
        {k.changed_at && (
          <p className="text-xs text-muted-foreground">
            Last change: {k.enabled ? "enabled" : "disabled"} {who(k)}
            {k.reason ? ` — “${k.reason}”` : ""}
          </p>
        )}
        {!target && k.env_override && <p className="text-xs text-destructive-text">Forced on by env KILL_SWITCH=1 on the actuator: it cannot be disabled from the UI.</p>}
        <label className="flex flex-col gap-1.5">
          <span className="text-xs font-medium text-muted-foreground">
            Reason <span className="text-destructive">*</span>
          </span>
          <Textarea rows={2} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} autoFocus />
        </label>
      </ConfirmDialog>
    </>
  );
}
