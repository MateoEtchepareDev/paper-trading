/* Pure margin rules for the web forms (F28). The backend checks every amount again; these only
   stop an obviously wrong entry before it is sent, and pick the banner and the badges. The margin
   rules file is approximate for the hourly rate and the isolated ratios, so the page marks those. */
import { add, compare, isDecimal, isPositive, type Decimal } from "../money/decimal";
import type { MarginMode, MarginOpen, MarginStatus } from "../api/margin";

export type Banner = "margin_call" | "liquidation";

/* The values the page marks "approximate": the hourly rate is a fixture, and the isolated margin
   call and liquidation ratios are to confirm against the Binance UI. */
export function isApproximate(field: "hourly_rate" | "level_limits" | "liquidation_fee", mode: MarginMode): boolean {
  if (field === "hourly_rate") {
    return true;
  }
  if (field === "liquidation_fee") {
    return false;
  }
  return mode === "ISOLATED";
}

export function bannerFor(status: MarginStatus): Banner | null {
  if (status === "liquidation") {
    return "liquidation";
  }
  return status === "margin_call" ? "margin_call" : null;
}

/* ok: above the margin-call level; warn: at or below the call, above liquidation; down: at or
   below liquidation. A missing level (no priced collateral) is ok: there is no level to show. */
export function levelTone(level: Decimal | null, callLevel: Decimal, liquidationLevel: Decimal): "ok" | "warn" | "down" {
  if (level === null) {
    return "ok";
  }
  if (compare(level, liquidationLevel) <= 0) {
    return "down";
  }
  return compare(level, callLevel) <= 0 ? "warn" : "ok";
}

export function debtOf(account: MarginOpen, asset: string): Decimal {
  const loan = account.loans[asset];
  return loan === undefined ? "0" : add(loan.principal, loan.interest);
}

/* The problem with an amount to borrow or repay, as an i18n key, or null when it can be sent. */
export function loanProblem(
  kind: "borrow" | "repay",
  amount: string,
  limit: Decimal | null,
): "amount" | "max" | "debt" | null {
  if (!isDecimal(amount) || !isPositive(amount)) {
    return "amount";
  }
  if (limit === null) {
    return null;
  }
  if (compare(amount, limit) > 0) {
    return kind === "borrow" ? "max" : "debt";
  }
  return null;
}

export function orderProblem(type: "LIMIT" | "MARKET", quantity: string, price: string): "quantity" | "price" | null {
  if (!isDecimal(quantity) || !isPositive(quantity)) {
    return "quantity";
  }
  if (type === "LIMIT" && (!isDecimal(price) || !isPositive(price))) {
    return "price";
  }
  return null;
}

export function statusKey(status: MarginStatus): string {
  return `marginPage.status.${status}`;
}
