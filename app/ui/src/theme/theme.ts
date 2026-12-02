/** Light/dark theme (§8): `data-theme` on <html>, persisted in localStorage. A module-level store read
 * through `useSyncExternalStore` — no provider and no extra dependency. index.html applies the stored
 * theme before the first paint; this module keeps it in sync afterwards. */
import { useSyncExternalStore } from "react";

export type Theme = "light" | "dark";

export const THEME_KEY = "rcagent-theme";

function storedTheme(): Theme | null {
  try {
    const v = localStorage.getItem(THEME_KEY);
    return v === "light" || v === "dark" ? v : null;
  } catch {
    return null;
  }
}

let current: Theme = storedTheme() ?? "dark";
const listeners = new Set<() => void>();

export function applyTheme(theme: Theme = current) {
  if (typeof document !== "undefined") document.documentElement.dataset.theme = theme;
}

export function setTheme(theme: Theme) {
  current = theme;
  try {
    localStorage.setItem(THEME_KEY, theme);
  } catch {
    // storage unavailable (private mode): the theme still applies for this page
  }
  applyTheme(theme);
  listeners.forEach((l) => l());
}

export const toggleTheme = () => setTheme(current === "light" ? "dark" : "light");

export function useTheme(): { theme: Theme; toggle: () => void; setTheme: (t: Theme) => void } {
  const theme = useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => current,
    () => current,
  );
  return { theme, toggle: toggleTheme, setTheme };
}
