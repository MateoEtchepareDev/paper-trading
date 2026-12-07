import { describe, expect, it } from "vitest";

import { initTheme, resolveTheme, THEME_KEY } from "../src/theme/theme";

describe("theme choice", () => {
  it("follows the system the first time", () => {
    expect(resolveTheme(null, true)).toBe("dark");
    expect(resolveTheme(null, false)).toBe("light");
  });

  it("the saved choice wins over the system", () => {
    expect(resolveTheme("light", true)).toBe("light");
    expect(resolveTheme("dark", false)).toBe("dark");
    expect(resolveTheme("sepia", false)).toBe("light");
  });

  it("initTheme applies and keeps the saved choice", () => {
    window.localStorage.setItem(THEME_KEY, "dark");
    expect(initTheme()).toBe("dark");
    expect(document.documentElement.dataset.theme).toBe("dark");
  });
});
