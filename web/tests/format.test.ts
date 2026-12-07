import { describe, expect, it } from "vitest";

import { formatAmount, formatNumber, formatPercent } from "../src/format/format";
import { localeFor } from "../src/i18n";

describe("number formatting follows the language", () => {
  it("English groups with commas and a dot", () => {
    expect(formatNumber(1234.5, localeFor("en"))).toBe("1,234.5");
  });

  it("Spanish groups with dots and a comma, even below ten thousand", () => {
    expect(formatNumber(1234.5, localeFor("es"))).toBe("1.234,5");
  });

  it("percent and amounts follow the same rules", () => {
    expect(formatPercent(0.1234, localeFor("en"))).toBe("12.34%");
    expect(formatPercent(0.1234, localeFor("es"))).toMatch(/^12,34\s%$/);
    expect(formatAmount(10000, "USDT", localeFor("en"), 2)).toBe("10,000 USDT");
  });

  it("unknown languages fall back to English", () => {
    expect(localeFor("fr")).toBe("en-US");
  });
});
