import { browserStorage } from "../i18n";

export type Theme = "light" | "dark";
export const THEME_KEY = "pt.theme";

export function resolveTheme(stored: string | null, prefersDark: boolean): Theme {
  if (stored === "light" || stored === "dark") {
    return stored;
  }
  return prefersDark ? "dark" : "light";
}

export function systemPrefersDark(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-color-scheme: dark)").matches
  );
}

export function applyTheme(theme: Theme): void {
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
}

export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
}

export function storedTheme(): string | null {
  return browserStorage()?.getItem(THEME_KEY) ?? null;
}

export function saveTheme(theme: Theme): void {
  browserStorage()?.setItem(THEME_KEY, theme);
}

export function initTheme(): Theme {
  const theme = resolveTheme(storedTheme(), systemPrefersDark());
  applyTheme(theme);
  return theme;
}
