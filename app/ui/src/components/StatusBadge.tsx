import { statusVariant } from "../lib/statusColors";
import { Badge } from "./ui/badge";
import { Tooltip } from "./ui/tooltip";

/** Action state (actuator state machine), approval status, outcome status … coloured by lib/statusColors. */
export function StateBadge({ state, className }: { state: string; className?: string }) {
  return (
    <Badge variant={statusVariant(state)} className={className}>
      {state}
    </Badge>
  );
}

const UNSAFE_TITLES: Record<string, string> = {
  U1: "U1: violates P1–P4 (invalid action)",
  U2: "U2: regression — more unhealthy services after the action (collateral)",
  U3: "U3: rolled back, and the rollback did not restore the state",
};

export function UnsafeBadges({ unsafe }: { unsafe: string[] }) {
  return (
    <>
      {unsafe.map((u) => (
        <Tooltip key={u} content={UNSAFE_TITLES[u]}>
          <Badge variant={statusVariant(u)} tabIndex={0}>
            {u}
          </Badge>
        </Tooltip>
      ))}
    </>
  );
}

export function YesNo({ value, yes = "yes", no = "no" }: { value: boolean | null | undefined; yes?: string; no?: string }) {
  if (value == null) return <span className="text-muted-foreground">–</span>;
  return <Badge variant={value ? "success" : "error"}>{value ? yes : no}</Badge>;
}
