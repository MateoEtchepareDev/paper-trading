import { describe, expect, it } from "vitest";

import {
  add,
  compare,
  formatDecimal,
  isDecimal,
  isPositive,
  isZero,
  multiply,
  percentOf,
  quotientDownToStep,
  roundDownToStep,
  subtract,
} from "../src/money/decimal";

describe("decimal strings", () => {
  it("adds without floats: 0.1 + 0.2 is exactly 0.3", () => {
    expect(add("0.1", "0.2")).toBe("0.3");
    expect(0.1 + 0.2).not.toBe(0.3);
  });

  it("keeps 18-digit amounts exact", () => {
    expect(add("123456789012345678", "1")).toBe("123456789012345679");
    expect(subtract("1000000000000000000.000000000000000001", "0.000000000000000001")).toBe(
      "1000000000000000000",
    );
    expect(multiply("999999999999.999999999", "1000")).toBe("999999999999999.999999");
  });

  it("subtracts into negatives and drops trailing zeros", () => {
    expect(subtract("1.50", "2")).toBe("-0.5");
    expect(add("2.500", "0.5")).toBe("3");
    expect(subtract("1", "1.0")).toBe("0");
  });

  it("compares by value, not by text", () => {
    expect(compare("10", "9.99")).toBe(1);
    expect(compare("0.10", "0.1")).toBe(0);
    expect(compare("-1", "0")).toBe(-1);
  });

  it("rounds down to a step, also for negative values", () => {
    expect(roundDownToStep("0.123456789", "0.00001")).toBe("0.12345");
    expect(roundDownToStep("1.19", "0.1")).toBe("1.1");
    expect(roundDownToStep("-1.11", "0.1")).toBe("-1.2");
    expect(roundDownToStep("5", "0.5")).toBe("5");
  });

  it("refuses a step that is not positive", () => {
    expect(() => roundDownToStep("1", "0")).toThrow(RangeError);
  });

  it("takes a whole-percent share exactly", () => {
    expect(percentOf("2", 25)).toBe("0.5");
    expect(percentOf("0.00000003", 75)).toBe("0.0000000225");
    expect(percentOf("123.45", 100)).toBe("123.45");
    expect(() => percentOf("1", 101)).toThrow(RangeError);
    expect(() => percentOf("1", 33.5)).toThrow(RangeError);
  });

  it("reports sign and zero", () => {
    expect(isPositive("0.00000001")).toBe(true);
    expect(isPositive("0.0")).toBe(false);
    expect(isZero("0.000")).toBe(true);
  });

  it("accepts only plain decimal text", () => {
    expect(isDecimal("12.5")).toBe(true);
    expect(isDecimal("-0.1")).toBe(true);
    expect(isDecimal("1e3")).toBe(false);
    expect(isDecimal("NaN")).toBe(false);
    expect(() => add("abc", "1")).toThrow(RangeError);
  });
});

describe("decimal display", () => {
  it("groups and separates by language", () => {
    expect(formatDecimal("1234.5", "en-US")).toBe("1,234.5");
    expect(formatDecimal("1234.5", "es-ES")).toBe("1.234,5");
  });

  it("keeps the digits of a long amount", () => {
    expect(formatDecimal("123456789012345678.123", "en-US", 3)).toBe("123,456,789,012,345,678.123");
  });
});

describe("buying power", () => {
  it("gives the amount a balance buys at a price, rounded down to the step", () => {
    expect(quotientDownToStep("100", "3", "0.01")).toBe("33.33");
    expect(quotientDownToStep("1", "60000.5", "0.00001")).toBe("0.00001");
    expect(quotientDownToStep("0.3", "0.1", "1")).toBe("3");
    expect(quotientDownToStep("10", "0.1", "0.5")).toBe("100");
  });

  it("is zero for an empty balance and refuses a zero price", () => {
    expect(quotientDownToStep("0", "2", "0.1")).toBe("0");
    expect(() => quotientDownToStep("1", "0", "0.1")).toThrow(RangeError);
  });
});
