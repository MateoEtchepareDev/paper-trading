import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

const TOKENS = resolve(process.cwd(), "src", "theme", "tokens.css");

function declarationsFor(css: string, selector: string): Record<string, string> {
  const blocks = [...css.matchAll(/([^{}]+)\{([^}]*)\}/g)];
  const found = blocks.find((block) => block[1]?.includes(selector));
  if (!found) {
    throw new Error(`no block for ${selector}`);
  }
  const declarations: Record<string, string> = {};
  for (const [, name, value] of (found[2] ?? "").matchAll(/(--[\w-]+)\s*:\s*([^;]+);/g)) {
    if (name && value) {
      declarations[name] = value.trim();
    }
  }
  return declarations;
}

function channel(hex: string, offset: number): number {
  const value = parseInt(hex.slice(offset, offset + 2), 16) / 255;
  return value <= 0.03928 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
}

export function luminance(hex: string): number {
  const digits = hex.replace("#", "");
  return 0.2126 * channel(digits, 0) + 0.7152 * channel(digits, 2) + 0.0722 * channel(digits, 4);
}

export function contrast(foreground: string, background: string): number {
  const [light, dark] = [luminance(foreground), luminance(background)].sort((a, b) => b - a) as [
    number,
    number,
  ];
  return (light + 0.05) / (dark + 0.05);
}

const PAIRS: [string, string][] = [
  ["--text", "--bg"],
  ["--text", "--panel"],
  ["--text", "--raise"],
  ["--dim", "--bg"],
  ["--dim", "--panel"],
  ["--dim", "--raise"],
  ["--up", "--panel"],
  ["--down", "--panel"],
  ["--accent-text", "--accent"],
];

const THEMES: [string, string][] = [
  ["light", ":root"],
  ["dark", '[data-theme="dark"]'],
];

describe("contrast of text and background tokens", () => {
  const css = readFileSync(TOKENS, "utf8");
  for (const [theme, selector] of THEMES) {
    const values = declarationsFor(css, selector);
    for (const [text, background] of PAIRS) {
      it(`${theme}: ${text} on ${background} is at least 4.5:1`, () => {
        const ratio = contrast(values[text] ?? "", values[background] ?? "");
        expect(ratio).toBeGreaterThanOrEqual(4.5);
      });
    }
    it(`${theme}: the focus ring is at least 3:1 on the panel`, () => {
      expect(contrast(values["--focus"] ?? "", values["--panel"] ?? "")).toBeGreaterThanOrEqual(3);
    });
  }
});
