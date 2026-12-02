/** Last successful fetch of a page's main query (keyed by route root) + whether the backend serves fixture data. Module store, no provider. */
import { useSyncExternalStore } from "react";

type State = { last: { key: string; at: number } | null; fixture: boolean };
let state: State = { last: null, fixture: false };
const listeners = new Set<() => void>();
const emit = () => listeners.forEach((l) => l());

/** Record a successful fetch for the page at route root `key` (e.g. "/", "/incidents"); `at` is the query's `dataUpdatedAt`, so cached data keeps its true age. */
export function markFresh(key: string, at: number) {
  if (state.last?.key === key && state.last.at === at) return;
  state = { ...state, last: { key, at } };
  emit();
}
export function markFixture(on: boolean) {
  if (state.fixture !== on) {
    state = { ...state, fixture: on };
    emit();
  }
}
export function useFreshness(): State {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => state,
    () => state,
  );
}
