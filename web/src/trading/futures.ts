/* The futures order form's rules and request bodies (F25). The form sends quantity, price and
   stop only: the backend refuses quote, percent, trailing and take-profit sizes on futures. Local
   checks reuse the spot filters, and the backend stays the authority for the leverage bracket,
   the liquidation distance and the mode refusals. */
import type { PlaceOrderBody } from "../api/types";
import { isDecimal } from "../money/decimal";
import { checkOrder, type MarketRules, type OrderDraft } from "./rules";

export const LEVERAGE_MIN = 1;
export const LEVERAGE_MAX = 125;

export type FuturesKind =
  | "LIMIT"
  | "POST_ONLY"
  | "MARKET"
  | "STOP_LIMIT"
  | "STOP_MARKET"
  | "TAKE_PROFIT"
  | "TAKE_PROFIT_MARKET";
export type FuturesSide = "BUY" | "SELL";
export type PositionSide = "BOTH" | "LONG" | "SHORT";
export type FuturesField = "price" | "quantity" | "stop" | "takeProfit" | "stopLoss";
export type FuturesTif = "GTC" | "IOC" | "FOK" | "GTD";

export interface FuturesValues {
  price: string;
  quantity: string;
  stop: string;
  /* F26: the attached take profit and stop loss (placed when the order fills). */
  takeProfit?: string;
  stopLoss?: string;
}

export const EMPTY_FUTURES_VALUES: FuturesValues = { price: "", quantity: "", stop: "" };
export const FUTURES_KINDS: readonly FuturesKind[] = [
  "LIMIT",
  "POST_ONLY",
  "MARKET",
  "STOP_LIMIT",
  "STOP_MARKET",
  "TAKE_PROFIT",
  "TAKE_PROFIT_MARKET",
];
/* The kinds with a time in force (post only and market orders have none). */
export const TIF_KINDS: readonly FuturesKind[] = ["LIMIT", "STOP_LIMIT", "TAKE_PROFIT"];
/* The kinds that can close the whole position with closePosition. */
export const CLOSE_POSITION_KINDS: readonly FuturesKind[] = ["STOP_MARKET", "TAKE_PROFIT_MARKET"];
/* The kinds an attached take profit and stop loss can go on (not the take-profit kinds). */
export const ATTACH_KINDS: readonly FuturesKind[] = ["LIMIT", "POST_ONLY", "MARKET", "STOP_LIMIT", "STOP_MARKET"];

export interface FieldProblem {
  key: string;
  details: Record<string, string>;
}

/* The fields a kind needs. closePosition takes no quantity: the whole position closes. */
export function fieldsOf(kind: FuturesKind, closePosition = false): FuturesField[] {
  switch (kind) {
    case "MARKET":
      return ["quantity"];
    case "STOP_MARKET":
    case "TAKE_PROFIT_MARKET":
      return closePosition ? ["stop"] : ["stop", "quantity"];
    case "STOP_LIMIT":
    case "TAKE_PROFIT":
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
    case "TAKE_PROFIT":
      return { kind: "STOP_LOSS_LIMIT", stop: values.stop, price: values.price, quantity: values.quantity };
    case "TAKE_PROFIT_MARKET":
      return { kind: "STOP_LOSS", stop: values.stop, quantity: values.quantity };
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
  closePosition = false,
): Map<FuturesField, FieldProblem> {
  const found = new Map<FuturesField, FieldProblem>();
  for (const field of fieldsOf(kind, closePosition)) {
    const value = values[field] ?? "";
    if (value === "") {
      found.set(field, { key: "order.required", details: {} });
    } else if (!isDecimal(value)) {
      found.set(field, { key: "order.notNumber", details: {} });
    }
  }
  if (found.size > 0) {
    return found;
  }
  const draft = draftOf(kind, values);
  for (const problem of checkOrder(closePosition ? { ...draft, quantity: undefined } : draft, rules)) {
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
  /* F26: closePosition (STOP_MARKET and TAKE_PROFIT_MARKET), a time in force, and the attached
     take profit and stop loss in price text; a blank attached price is not sent. */
  closePosition?: boolean;
  tif?: FuturesTif;
  goodTillDate?: number;
  takeProfit?: string;
  stopLoss?: string;
}

/* The date and time of a datetime-local value as milliseconds, or undefined when it is not a date. */
export function expiryMs(value: string): number | undefined {
  const ms = new Date(value).getTime();
  return value === "" || Number.isNaN(ms) ? undefined : ms;
}

/* The attached take profit and stop loss of a request, from the form's text (blank ones are left out). */
function attachedOf(options: OrderOptions): Partial<PlaceOrderBody> {
  const extra: Partial<PlaceOrderBody> = {};
  if (options.takeProfit !== undefined && options.takeProfit !== "") {
    extra.take_profit = options.takeProfit;
  }
  if (options.stopLoss !== undefined && options.stopLoss !== "") {
    extra.stop_loss = options.stopLoss;
  }
  return extra;
}

/* The time in force sent with a kind: the form's choice, else GTC (the default of the limit kinds). */
function tifOf(options: OrderOptions): Partial<PlaceOrderBody> {
  if (options.tif === undefined) {
    return {};
  }
  return options.tif === "GTD"
    ? { tif: "GTD", good_till_date: options.goodTillDate }
    : { tif: options.tif };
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
  /* closePosition replaces the quantity and cannot carry reduce-only (Binance's refusal). */
  const closing = options.closePosition === true && CLOSE_POSITION_KINDS.includes(kind);
  const sized = closing ? { ...base, reduce_only: false, close_position: true } : base;
  const attached = ATTACH_KINDS.includes(kind) && !closing ? attachedOf(options) : {};
  const tif = TIF_KINDS.includes(kind) ? tifOf({ ...options, tif: options.tif ?? "GTC" }) : {};
  switch (kind) {
    case "LIMIT":
      return { ...sized, ...attached, type: "LIMIT", price: values.price, quantity: values.quantity, ...tif };
    case "POST_ONLY":
      return { ...sized, ...attached, type: "LIMIT_MAKER", price: values.price, quantity: values.quantity };
    case "MARKET":
      return { ...sized, ...attached, type: "MARKET", quantity: values.quantity };
    case "STOP_LIMIT":
      return {
        ...sized,
        ...attached,
        type: "STOP_LOSS_LIMIT",
        stop: values.stop,
        price: values.price,
        quantity: values.quantity,
        ...tif,
      };
    case "STOP_MARKET":
      return closing
        ? { ...sized, type: "STOP_LOSS", stop: values.stop }
        : { ...sized, ...attached, type: "STOP_LOSS", stop: values.stop, quantity: values.quantity };
    case "TAKE_PROFIT":
      return {
        ...sized,
        type: "TAKE_PROFIT",
        stop: values.stop,
        price: values.price,
        quantity: values.quantity,
        ...tif,
      };
    case "TAKE_PROFIT_MARKET":
      return closing
        ? { ...sized, type: "TAKE_PROFIT_MARKET", stop: values.stop }
        : { ...sized, type: "TAKE_PROFIT_MARKET", stop: values.stop, quantity: values.quantity };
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
