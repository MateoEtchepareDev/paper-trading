import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, resolve } from "node:path";

import { describe, expect, it } from "vitest";

const SRC = resolve(process.cwd(), "src");
const TOKENS = join(SRC, "theme", "tokens.css");
const COLOUR = /#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\(/;

function filesUnder(folder: string): string[] {
  return readdirSync(folder).flatMap((name) => {
    const path = join(folder, name);
    if (statSync(path).isDirectory()) {
      return filesUnder(path);
    }
    return /\.(tsx?|css|json)$/.test(name) ? [path] : [];
  });
}

describe("colours live only in tokens.css", () => {
  const files = filesUnder(SRC).filter((path) => path !== TOKENS);

  it("scans the source tree", () => {
    expect(files.length).toBeGreaterThan(20);
  });

  for (const path of files) {
    it(`${path.slice(SRC.length + 1)} has no colour literal`, () => {
      expect(readFileSync(path, "utf8")).not.toMatch(COLOUR);
    });
  }
});
