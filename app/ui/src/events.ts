/** Live events of the control plane: one shared WebSocket to `/ws/events/` with reconnect.
 *
 * Messages are `{kind, ...payload}` (apps/incidents/consumers.py): `incident.stage`, `action.updated`,
 * `approval.requested`, `approval.decided`, `kill_switch.changed`. The database stays the truth; events
 * only patch or invalidate cached queries, so a missed event is repaired by the next refetch.
 */
import { useEffect, useRef, useSyncExternalStore } from "react";
import type { ActionAudit, Approval, KillSwitch } from "./api";

/** `t` = ISO UTC time of the stage. Runner stages: queued, baseline, injected, detecting, detected, ranked,
 * remediating, cleanup, record_written, failed; brain stages: slo_before, deciding, policy, awaiting_approval,
 * acting, verifying, rollback, done. */
export type StageEvent = { kind: "incident.stage"; run_id: string; stage: string; detail: unknown; source: string | null; t?: string };
export type LiveEvent =
  | StageEvent
  | { kind: "action.updated"; action: ActionAudit }
  | { kind: "approval.requested"; approval: Approval }
  | { kind: "approval.decided"; approval: Approval }
  | { kind: "kill_switch.changed"; kill_switch: KillSwitch };

export type SocketStatus = "connecting" | "open" | "closed";

type Listener = (e: LiveEvent) => void;
const listeners = new Set<Listener>();
const statusListeners = new Set<() => void>();
let socket: WebSocket | null = null;
let status: SocketStatus = "closed";
let attempt = 0;
let timer: ReturnType<typeof setTimeout> | undefined;

function setStatus(s: SocketStatus) {
  status = s;
  statusListeners.forEach((l) => l());
}

function connect() {
  if (typeof WebSocket === "undefined" || socket) return;
  const url = `${window.location.protocol === "https:" ? "wss" : "ws"}://${window.location.host}/ws/events/`;
  const ws = new WebSocket(url);
  socket = ws;
  setStatus("connecting");
  ws.onopen = () => {
    attempt = 0;
    setStatus("open");
  };
  ws.onmessage = (m: MessageEvent) => {
    let data: LiveEvent;
    try {
      data = JSON.parse(String(m.data)) as LiveEvent;
    } catch {
      return;
    }
    listeners.forEach((l) => l(data));
  };
  ws.onclose = () => {
    if (socket === ws) socket = null;
    setStatus("closed");
    if (listeners.size > 0) {
      clearTimeout(timer);
      timer = setTimeout(connect, Math.min(30_000, 1000 * 2 ** attempt++));
    }
  };
}

export function subscribe(listener: Listener): () => void {
  listeners.add(listener);
  connect();
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      clearTimeout(timer);
      const ws = socket;
      socket = null;
      ws?.close();
    }
  };
}

/** Call `handler` for every live event while the component is mounted (latest handler, one subscription). */
export function useLiveEvents(handler: Listener): void {
  const ref = useRef(handler);
  useEffect(() => {
    ref.current = handler;
  });
  useEffect(() => subscribe((e) => ref.current(e)), []);
}

export function useSocketStatus(): SocketStatus {
  return useSyncExternalStore(
    (cb) => {
      statusListeners.add(cb);
      return () => statusListeners.delete(cb);
    },
    () => status,
  );
}
