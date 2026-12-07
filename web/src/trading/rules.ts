/* The order form's local checks: tick, step, minimum quantity and minimum notional. They match
   the backend's filters and codes, so the form can say what the backend would say. The backend
   stays the authority; its error is still shown if it refuses an order these checks let through. */
import { compare, multiply, roundDownToStep } from "../money/decimal";

export type OrderKind = "LIMIT" | "MARKET" | "STOP_LOSS_LIMIT" | "STOP_LOSS" | "OCO";

export interface MarketRules {
  tick_size: string;
  step_size: string;
  min_qty: string;
  min_notional: string | null;
}

export interface OrderDraft {
  kind: OrderKind;
  price?: string;
  quantity?: string;
  stop?: string;
  takeProfit?: string;
}

export type RuleField = "price" | "quantity" | "stop" | "takeProfit";

export interface RuleProblem {
  field: RuleField;
  code: "filter_price" | "filter_lot_size" | "filter_min_notional";
  details: Record<string, string>;
}

function notMultiple(value: string, step: string): boolean {
  return compare(roundDownToStep(value, step), value) !== 0;
}

function priceProblems(draft: OrderDraft, rules: MarketRules): RuleProblem[] {
  const problems: RuleProblem[] = [];
  const prices: [RuleField, string | undefined][] = [
    ["price", draft.price],
    ["stop", draft.stop],
    ["takeProfit", draft.takeProfit],
  ];
  for (const [field, value] of prices) {
    if (value !== undefined && value !== "" && notMultiple(value, rules.tick_size)) {
      problems.push({ field, code: "filter_price", details: { tick_size: rules.tick_size } });
    }
  }
  return problems;
}

function quantityProblems(draft: OrderDraft, rules: MarketRules): RuleProblem[] {
  const quantity = draft.quantity;
  if (quantity === undefined || quantity === "") {
    return [];
  }
  if (notMultiple(quantity, rules.step_size)) {
    return [
      {
        field: "quantity",
        code: "filter_lot_size",
        details: { step_size: rules.step_size, min_qty: rules.min_qty },
      },
    ];
  }
  if (compare(quantity, rules.min_qty) < 0) {
    return [
      {
        field: "quantity",
        code: "filter_lot_size",
        details: { step_size: rules.step_size, min_qty: rules.min_qty },
      },
    ];
  }
  return [];
}

function notionalProblems(draft: OrderDraft, rules: MarketRules): RuleProblem[] {
  const price = draft.price;
  const quantity = draft.quantity;
  if (rules.min_notional === null || !price || !quantity || draft.kind === "MARKET") {
    return [];
  }
  const value = multiply(price, quantity);
  if (compare(value, rules.min_notional) < 0) {
    return [
      {
        field: "quantity",
        code: "filter_min_notional",
        details: { min_notional: rules.min_notional },
      },
    ];
  }
  return [];
}

/* Returns every problem, in form order. An empty list means the backend's filters will pass too
   (except for balances and the book, which only the backend knows). */
export function checkOrder(draft: OrderDraft, rules: MarketRules): RuleProblem[] {
  return [
    ...priceProblems(draft, rules),
    ...quantityProblems(draft, rules),
    ...notionalProblems(draft, rules),
  ];
}

export function snapToTick(value: string, rules: MarketRules): string {
  return roundDownToStep(value, rules.tick_size);
}
