import { useCallback, useState } from "react";

import { applyTheme, currentTheme, saveTheme, type Theme } from "./theme";

export function useTheme(): { theme: Theme; setTheme: (next: Theme) => void; toggle: () => void } {
  const [theme, setState] = useState<Theme>(currentTheme);
  const setTheme = useCallback((next: Theme) => {
    applyTheme(next);
    saveTheme(next);
    setState(next);
  }, []);
  const toggle = useCallback(() => {
    setTheme(currentTheme() === "dark" ? "light" : "dark");
  }, [setTheme]);
  return { theme, setTheme, toggle };
}
