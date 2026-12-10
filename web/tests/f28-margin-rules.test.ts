import { describe, expect, it } from "vitest";

import type { MarginOpen } from "../src/api/margin";
import { bannerFor, debtOf, isApproximate, levelTone, loanProblem, orderProblem } from "../src/margin/rules";

const account = (overrides: Partial<MarginOpen>): MarginOpen => ({
  owner: "cross",
  open: true,
  mode: "CROSS",
  symbol: null,
  leverage: 3,
  status: "ok",
  level: "1.6658",
  margin_call_level: "1.3",
  liquidation_level: "1.1",
  hourly_rate: "0.0001",
  liquidation_fee: "0.02",
  collateral: { BTC: "2" },
  loans: { USDT: { principal: "1000", interest: "0.2" } },
  interest_charged: "0.2",
  min_level: "1.6658",
  liquidations: 0,
  bad_debt: "0",
  max_borrowable: { USDT: "5000" },
  trigger_prices: {},
  ...overrides,
});

describe("margin level tone (F28 A2 levels)", () => {
  it("is ok above the call, warn at or below the call, down at or below liquidation", () => {
    expect(levelTone("1.5", "1.3", "1.1")).toBe("ok");
    expect(levelTone("1.3", "1.3", "1.1")).toBe("warn");
    expect(levelTone("1.2", "1.3", "1.1")).toBe("warn");
    expect(levelTone("1.1", "1.3", "1.1")).toBe("down");
    expect(levelTone(null, "1.3", "1.1")).toBe("ok");
  });

  it("maps the status to a banner, and none when ok", () => {
    expect(bannerFor("ok")).toBeNull();
    expect(bannerFor("margin_call")).toBe("margin_call");
    expect(bannerFor("liquidation")).toBe("liquidation");
  });
});

describe("approximate values", () => {
  it("marks the hourly rate always and the isolated levels only", () => {
    expect(isApproximate("hourly_rate", "CROSS")).toBe(true);
    expect(isApproximate("level_limits", "CROSS")).toBe(false);
    expect(isApproximate("level_limits", "ISOLATED")).toBe(true);
    expect(isApproximate("liquidation_fee", "ISOLATED")).toBe(false);
  });
});

describe("loan amounts", () => {
  it("refuses a borrow above the maximum and a repay above the debt", () => {
    expect(loanProblem("borrow", "5001", "5000")).toBe("max");
    expect(loanProblem("borrow", "5000", "5000")).toBeNull();
    expect(loanProblem("repay", "1000.21", "1000.2")).toBe("debt");
    expect(loanProblem("repay", "1000.2", "1000.2")).toBeNull();
  });

  it("refuses an amount that is not a positive decimal", () => {
    expect(loanProblem("borrow", "", null)).toBe("amount");
    expect(loanProblem("borrow", "0", null)).toBe("amount");
    expect(loanProblem("repay", "abc", "10")).toBe("amount");
  });

  it("sums principal and interest as the debt", () => {
    expect(debtOf(account({}), "USDT")).toBe("1000.2");
    expect(debtOf(account({}), "BTC")).toBe("0");
  });
});

describe("margin order", () => {
  it("needs a quantity, and a price for a limit order", () => {
    expect(orderProblem("LIMIT", "0.1", "")).toBe("price");
    expect(orderProblem("MARKET", "0.1", "")).toBeNull();
    expect(orderProblem("MARKET", "", "")).toBe("quantity");
  });
});
