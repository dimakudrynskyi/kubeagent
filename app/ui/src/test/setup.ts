import "@testing-library/jest-dom/vitest";

/** In-memory WebSocket: tests push server events with `FakeWebSocket.emit(...)`; nothing touches the network. */
export class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  url: string;
  onopen: (() => void) | null = null;
  onmessage: ((m: { data: string }) => void) | null = null;
  onclose: (() => void) | null = null;
  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }
  send() {}
  close() {
    FakeWebSocket.instances = FakeWebSocket.instances.filter((w) => w !== this);
    this.onclose?.();
  }
  static emit(event: Record<string, unknown>) {
    for (const ws of FakeWebSocket.instances) ws.onmessage?.({ data: JSON.stringify(event) });
  }
}

globalThis.WebSocket = FakeWebSocket as unknown as typeof WebSocket;
