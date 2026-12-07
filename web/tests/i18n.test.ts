import { describe, expect, it } from "vitest";

import en from "../src/i18n/en.json";
import es from "../src/i18n/es.json";

function keysOf(value: unknown, prefix = ""): string[] {
  if (typeof value !== "object" || value === null) {
    return [prefix];
  }
  return Object.entries(value).flatMap(([key, child]) => keysOf(child, `${prefix}${key}.`));
}

function leavesOf(value: unknown, prefix = ""): string[] {
  return keysOf(value, prefix).map((key) => key.replace(/\.$/, ""));
}

describe("translations", () => {
  it("en.json and es.json have identical key sets", () => {
    const english = leavesOf(en).sort();
    const spanish = leavesOf(es).sort();
    expect(spanish).toEqual(english);
  });

  it("no translation is empty", () => {
    for (const file of [en, es]) {
      for (const key of leavesOf(file)) {
        const value = key.split(".").reduce<unknown>((node, part) => {
          return (node as Record<string, unknown>)[part];
        }, file);
        expect(typeof value === "string" && value.trim().length > 0, key).toBe(true);
      }
    }
  });
});
