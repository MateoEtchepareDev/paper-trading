import { describe, expect, it } from "vitest";

import { checkOrder, type MarketRules } from "../src/trading/rules";
import { toCsv } from "../src/trading/csv";

const RULES: MarketRules = {
  tick_size: "0.01",
  step_size: "0.00001",
  min_qty: "0.0001",
  min_notional: "5",
};

describe("local order checks match the backend filters", () => {
  it("passes a valid limit order", () => {
    expect(checkOrder({ kind: "LIMIT", price: "60000.5", quantity: "0.001" }, RULES)).toEqual([]);
  });

  it("refuses a price that is not a tick multiple, at the price field", () => {
    expect(checkOrder({ kind: "LIMIT", price: "60000.123", quantity: "1" }, RULES)).toEqual([
      { field: "price", code: "filter_price", details: { tick_size: "0.01" } },
    ]);
  });

  it("refuses a quantity off the step, and one below the minimum", () => {
    const off = checkOrder({ kind: "MARKET", quantity: "0.000015" }, RULES);
    expect(off).toEqual([
      {
        field: "quantity",
        code: "filter_lot_size",
        details: { step_size: "0.00001", min_qty: "0.0001" },
      },
    ]);
    const small = checkOrder({ kind: "MARKET", quantity: "0.00001" }, RULES);
    expect(small).toEqual([
      {
        field: "quantity",
        code: "filter_lot_size",
        details: { step_size: "0.00001", min_qty: "0.0001" },
      },
    ]);
  });

  it("refuses an order below the minimum notional", () => {
    expect(checkOrder({ kind: "LIMIT", price: "0.5", quantity: "9" }, RULES)).toEqual([
      { field: "quantity", code: "filter_min_notional", details: { min_notional: "5" } },
    ]);
  });

  it("checks the stop and take-profit prices of an OCO too", () => {
    const problems = checkOrder(
      { kind: "OCO", stop: "100.001", takeProfit: "200", price: "99.5", quantity: "1" },
      RULES,
    );
    expect(problems.map((p) => p.field)).toEqual(["stop"]);
  });

  it("uses exact decimals: 0.1 + 0.2 is not a problem for a 0.3 tick", () => {
    const tenth = { ...RULES, tick_size: "0.1", step_size: "0.1", min_qty: "0.1", min_notional: null };
    expect(checkOrder({ kind: "LIMIT", price: "0.3", quantity: "0.1" }, tenth)).toEqual([]);
  });
});

describe("csv", () => {
  it("quotes commas, quotes and line breaks and keeps decimals exact", () => {
    const text = toCsv(["a", "b"], [["x,y", '"q"'], ["0.1", null], ["multi\nline", 3]]);
    expect(text).toBe('a,b\r\n"x,y","""q"""\r\n0.1,\r\n"multi\nline",3\r\n');
  });
});
