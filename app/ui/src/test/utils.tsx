import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { vi } from "vitest";

export function renderWithClient(ui: React.ReactElement, { me = { username: "dmytro", is_staff: true }, initialEntries }: { me?: { username: string; is_staff: boolean }; initialEntries?: string[] } = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(["me"], me);
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={initialEntries}>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

type Route = { method?: string; path: string | RegExp; status?: number; body: unknown };

/** `fetch` mock answering by method + path (first match wins); unmatched requests → 404. */
export function mockFetch(routes: Route[]) {
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = (init?.method ?? "GET").toUpperCase();
    const r = routes.find((x) => (x.method ?? "GET") === method && (typeof x.path === "string" ? url.split("?")[0] === x.path : x.path.test(url)));
    const status = r ? (r.status ?? 200) : 404;
    const text = JSON.stringify(r ? r.body : { detail: "not found" });
    return new Response(text, { status, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fn);
  return fn;
}
