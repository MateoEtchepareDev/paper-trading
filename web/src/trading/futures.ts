/* The futures order form's rules and request bodies (F25). The form sends quantity, price and
   stop only: the backend refuses quote, percent, trailing and take-profit sizes on futures. Local
   checks reuse the spot filters, and the backend stays the authority for the leverage bracket,
   the liquidation distance and the mode refusals. */
import type { PlaceOrderBody } from "../api/types";
import { isDecimal } from "../money/decimal";
import { checkOrder, type MarketRules, type OrderDraft } from "./rules";

export const LEVERAGE_MIN = 1;
export const LEVERAGE_MAX = 125;

export type FuturesKind = "LIMIT" | "POST_ONLY" | "MARKET" | "STOP_LIMIT" | "STOP_MARKET";
export type FuturesSide = "BUY" | "SELL";
export type PositionSide = "BOTH" | "LONG" | "SHORT";
export type FuturesField = "price" | "quantity" | "stop";

export interface FuturesValues {
  price: string;
  quantity: string;
  stop: string;
}

export const EMPTY_FUTURES_VALUES: FuturesValues = { price: "", quantity: "", stop: "" };
export const FUTURES_KINDS: readonly FuturesKind[] = ["LIMIT", "POST_ONLY", "MARKET", "STOP_LIMIT", "STOP_MARKET"];

export interface FieldProblem {
  key: string;
  details: Record<string, string>;
}

export function fieldsOf(kind: FuturesKind): FuturesField[] {
  switch (kind) {
    case "MARKET":
      return ["quantity"];
    case "STOP_MARKET":
      return ["stop", "quantity"];
    case "STOP_LIMIT":
      return ["stop", "price", "quantity"];
    case "LIMIT":
    case "POST_ONLY":
      return ["price", "quantity"];
  }
}

function draftOf(kind: FuturesKind, values: FuturesValues): OrderDraft {
  switch (kind) {
    case "MARKET":
      return { kind: "MARKET", quantity: values.quantity };
    case "STOP_MARKET":
      return { kind: "STOP_LOSS", stop: values.stop, quantity: values.quantity };
    case "STOP_LIMIT":
      return { kind: "STOP_LOSS_LIMIT", stop: values.stop, price: values.price, quantity: values.quantity };
    case "LIMIT":
    case "POST_ONLY":
      return { kind: "LIMIT", price: values.price, quantity: values.quantity };
  }
}

/* The problem for each field: a blank or malformed value first, then the spot filters. */
export function checkFuturesOrder(
  kind: FuturesKind,
  values: FuturesValues,
  rules: MarketRules,
): Map<FuturesField, FieldProblem> {
  const found = new Map<FuturesField, FieldProblem>();
  for (const field of fieldsOf(kind)) {
    const value = values[field];
    if (value === "") {
      found.set(field, { key: "order.required", details: {} });
    } else if (!isDecimal(value)) {
      found.set(field, { key: "order.notNumber", details: {} });
    }
  }
  if (found.size > 0) {
    return found;
  }
  for (const problem of checkOrder(draftOf(kind, values), rules)) {
    if (problem.field === "takeProfit") {
      continue;
    }
    found.set(problem.field, { key: `errors.${problem.code}`, details: problem.details });
  }
  return found;
}

export interface OrderOptions {
  reduceOnly: boolean;
  positionSide: PositionSide;
}

export function futuresBody(
  kind: FuturesKind,
  side: FuturesSide,
  symbol: string,
  values: FuturesValues,
  options: OrderOptions,
): PlaceOrderBody {
  const base = {
    symbol,
    side,
    market: "futures",
    reduce_only: options.reduceOnly,
    position_side: options.positionSide,
  };
  switch (kind) {
    case "LIMIT":
      return { ...base, type: "LIMIT", price: values.price, quantity: values.quantity, tif: "GTC" };
    case "POST_ONLY":
      return { ...base, type: "LIMIT_MAKER", price: values.price, quantity: values.quantity };
    case "MARKET":
      return { ...base, type: "MARKET", quantity: values.quantity };
    case "STOP_LIMIT":
      return {
        ...base,
        type: "STOP_LOSS_LIMIT",
        stop: values.stop,
        price: values.price,
        quantity: values.quantity,
        tif: "GTC",
      };
    case "STOP_MARKET":
      return { ...base, type: "STOP_LOSS", stop: values.stop, quantity: values.quantity };
  }
}

/* The side of a position from its size, as Binance shows it in one-way mode too (the backend sends
   BOTH there): a negative size is a short. */
export function sideOfSize(size: string): "LONG" | "SHORT" {
  return size.startsWith("-") ? "SHORT" : "LONG";
}

/* A reduce-only market order for the whole position. A negative size is a short. */
export function closeBody(symbol: string, size: string, positionSide: PositionSide): PlaceOrderBody {
  const long = !size.startsWith("-");
  return {
    symbol,
    side: long ? "SELL" : "BUY",
    type: "MARKET",
    quantity: size.replace("-", ""),
    market: "futures",
    reduce_only: true,
    position_side: positionSide,
  };
}

/* Leverage is a whole number from 1 to the bracket's max leverage for the position's notional
   (the backend reports it as bracket_max_leverage). The problem is a translation key. */
export function leverageProblem(value: string, cap: number = LEVERAGE_MAX): string | null {
  if (!/^\d+$/.test(value)) {
    return "futures.leverageInvalid";
  }
  const leverage = Number(value);
  return leverage < LEVERAGE_MIN || leverage > cap ? "futures.leverageRange" : null;
}

/* A bracket field location from the backend, such as tiers[2].mmr: the row and the field. A
   location without a row (tiers) is the table as a whole. */
export interface BracketField {
  row: number;
  field: "floor" | "cap" | "max_leverage" | "mmr" | "cum";
}

const BRACKET_FIELDS = ["floor", "cap", "max_leverage", "mmr", "cum"] as const;

export function bracketFieldOf(location: string | undefined): BracketField | null {
  const match = /^tiers\[(\d+)\]\.(\w+)$/.exec(location ?? "");
  if (match === null) {
    return null;
  }
  const field = BRACKET_FIELDS.find((name) => name === match[2]);
  return field === undefined ? null : { row: Number(match[1]), field };
}
