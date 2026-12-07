import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

/* Node 25 ships its own experimental localStorage, which shadows jsdom's. Tests use a plain
   in-memory Storage instead, installed before any app module is imported. */
class MemoryStorage implements Storage {
  private readonly data = new Map<string, string>();

  get length(): number {
    return this.data.size;
  }

  clear(): void {
    this.data.clear();
  }

  getItem(key: string): string | null {
    return this.data.get(key) ?? null;
  }

  key(index: number): string | null {
    return [...this.data.keys()][index] ?? null;
  }

  removeItem(key: string): void {
    this.data.delete(key);
  }

  setItem(key: string, value: string): void {
    this.data.set(key, String(value));
  }
}

const storage = new MemoryStorage();
for (const target of [globalThis, window]) {
  Object.defineProperty(target, "localStorage", { configurable: true, value: storage });
}

afterEach(async () => {
  cleanup();
  vi.unstubAllGlobals();
  storage.clear();
  document.documentElement.removeAttribute("data-theme");
  const { i18n } = await import("../src/i18n");
  await i18n.changeLanguage("en");
});
