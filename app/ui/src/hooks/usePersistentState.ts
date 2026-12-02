import { useCallback, useState } from "react";

/** `useState` mirrored to localStorage (per-browser UI preferences only, e.g. the collapsed sidebar). */
export function usePersistentState<T>(key: string, initial: T): [T, (v: T) => void] {
  const [value, setValue] = useState<T>(() => {
    try {
      const raw = localStorage.getItem(key);
      return raw == null ? initial : (JSON.parse(raw) as T);
    } catch {
      return initial;
    }
  });
  const set = useCallback(
    (v: T) => {
      setValue(v);
      try {
        localStorage.setItem(key, JSON.stringify(v));
      } catch {
        // storage unavailable: keep the in-memory value
      }
    },
    [key],
  );
  return [value, set];
}
