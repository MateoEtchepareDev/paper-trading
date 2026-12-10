import { describe, expect, it } from "vitest";

import {
  defaultRangeEnd,
  isTyping,
  keyAction,
  localOf,
  orderBody,
  orderProblem,
  speedInterval,
  startBody,
  utcMs,
  type StartValues,
} from "../src/replay/rules";

const VALID: StartValues = {
  symbol: " btcusdt ",
  timeframe: "1h",
  start: "2026-01-01T00:00",
  end: "2026-01-31T00:00",
  at: "",
  wallet: "10000",
};

describe("replay times", () => {
  it("reads the form's UTC text as milliseconds and writes it back", () => {
    expect(utcMs("2026-01-01T00:00")).toBe(1_767_225_600_000);
    expect(utcMs("2026-01-01T00:00:30")).toBe(1_767_225_630_000);
    expect(utcMs("")).toBeNull();
    expect(utcMs("not a time")).toBeNull();
    expect(localOf(1_767_225_600_000)).toBe("2026-01-01T00:00");
  });

  it("ends a range 30 days after its start", () => {
    expect(defaultRangeEnd("2026-01-01T00:00")).toBe("2026-01-31T00:00");
    expect(defaultRangeEnd("")).toBe("");
  });
});

describe("start body", () => {
  it("builds the body for the server with the symbol upper-cased and no start bar when none is given", () => {
    expect(startBody(VALID, false)).toEqual({
      body: {
        symbol: "BTCUSDT",
        timeframe: "1h",
        start: 1_767_225_600_000,
        end: 1_769_817_600_000,
        initial_quote: 10000,
        bar_magnifier: false,
      },
    });
  });

  it("adds the start bar and the magnifier flag when given", () => {
    const built = startBody({ ...VALID, at: "2026-01-01T02:00" }, true);
    expect(built).toMatchObject({ body: { at: 1_767_232_800_000, bar_magnifier: true } });
  });

  it.each([
    [{ symbol: "  " }, "replay.problemSymbol"],
    [{ timeframe: "3m" }, "replay.problemTimeframe"],
    [{ end: "2025-12-31T00:00" }, "replay.problemRange"],
    [{ at: "2026-03-01T00:00" }, "replay.problemAt"],
    [{ wallet: "0" }, "replay.problemWallet"],
    [{ wallet: "1e3" }, "replay.problemWallet"],
  ])("refuses %o with its message key", (change, problem) => {
    expect(startBody({ ...VALID, ...change }, false)).toEqual({ problem });
  });
});

describe("order rules", () => {
  it("needs a quantity above zero, and a price only for a limit order", () => {
    expect(orderProblem({ side: "BUY", type: "MARKET", quantity: "", price: "" })).toBe("replay.problemQuantity");
    expect(orderProblem({ side: "BUY", type: "MARKET", quantity: "0", price: "" })).toBe("replay.problemQuantity");
    expect(orderProblem({ side: "BUY", type: "LIMIT", quantity: "0.1", price: "" })).toBe("replay.problemPrice");
    expect(orderProblem({ side: "BUY", type: "MARKET", quantity: "0.1", price: "" })).toBeNull();
  });

  it("sends a market order without a price and a limit order with one", () => {
    expect(orderBody({ side: "SELL", type: "MARKET", quantity: " 0.1 ", price: "60000" })).toEqual({
      side: "SELL",
      type: "MARKET",
      quantity: "0.1",
    });
    expect(orderBody({ side: "BUY", type: "LIMIT", quantity: "0.1", price: "60000" })).toEqual({
      side: "BUY",
      type: "LIMIT",
      quantity: "0.1",
      price: "60000",
    });
  });
});

describe("speed and keys", () => {
  it("plays one bar per interval", () => {
    expect(speedInterval(1)).toBe(1000);
    expect(speedInterval(2)).toBe(500);
    expect(speedInterval(0.5)).toBe(2000);
  });

  it("maps Space to play or pause and the Right arrow to a step", () => {
    expect(keyAction(" ")).toBe("toggle");
    expect(keyAction("ArrowRight")).toBe("step");
    expect(keyAction("ArrowLeft")).toBeNull();
  });

  it("leaves keys alone while a field or a button has the focus", () => {
    const input = document.createElement("input");
    const button = document.createElement("button");
    const div = document.createElement("div");
    expect(isTyping(input)).toBe(true);
    expect(isTyping(button)).toBe(true);
    expect(isTyping(div)).toBe(false);
    expect(isTyping(null)).toBe(false);
  });
});
