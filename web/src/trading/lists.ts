/* The spot OTO and OTOCO forms' rules and request bodies (F26 A1). A working order (a limit or a
   limit maker) places its pending order or pair only when it fills completely. An OTOCO's pending
   pair is an OCO: the above leg and the below leg. The backend checks the filters, the balance and
   Binance's type pairs; the form checks only that the fields the type needs are filled in. */
import type { OrderListBody } from "../api/types";
import { compare, isDecimal, multiply, roundDownToStep, subtract } from "../money/decimal";

export type ListKind = "OTO" | "OTOCO";
export type WorkingType = "LIMIT" | "LIMIT_MAKER";
export type PendingType =
  | "LIMIT"
  | "LIMIT_MAKER"
  | "MARKET"
  | "STOP_LOSS"
  | "STOP_LOSS_LIMIT"
  | "TAKE_PROFIT"
  | "TAKE_PROFIT_LIMIT";
export type LegField = "price" | "stop";

export const LIST_KINDS: readonly ListKind[] = ["OTO", "OTOCO"];
export const WORKING_TYPES: readonly WorkingType[] = ["LIMIT", "LIMIT_MAKER"];
/* The pending types of an OTO: any of the seven. */
export const OTO_PENDING_TYPES: readonly PendingType[] = [
  "LIMIT",
  "LIMIT_MAKER",
  "MARKET",
  "STOP_LOSS",
  "STOP_LOSS_LIMIT",
  "TAKE_PROFIT",
  "TAKE_PROFIT_LIMIT",
];
/* The OTOCO pair: the above leg takes a limit maker or a take profit, the below leg a stop loss. */
export const OTOCO_ABOVE_TYPES: readonly PendingType[] = [
  "LIMIT_MAKER",
  "TAKE_PROFIT",
  "TAKE_PROFIT_LIMIT",
  "STOP_LOSS",
  "STOP_LOSS_LIMIT",
];
export const OTOCO_BELOW_TYPES: readonly PendingType[] = ["STOP_LOSS", "STOP_LOSS_LIMIT", "TAKE_PROFIT", "TAKE_PROFIT_LIMIT"];

export interface LegValues {
  type: PendingType;
  price: string;
  stop: string;
}

export interface ListValues {
  working: WorkingType;
  price: string;
  quantity: string;
  /* The OTO's pending leg, or the OTOCO's above and below legs. */
  first: LegValues;
  second: LegValues;
}

/* The form's start for each list: an OTO's pending leg is a limit; an OTOCO's pair is a limit maker
   above and a stop loss below. */
export function emptyListValues(kind: ListKind): ListValues {
  return kind === "OTO"
    ? { working: "LIMIT", price: "", quantity: "", first: { type: "LIMIT", price: "", stop: "" }, second: { type: "STOP_LOSS", price: "", stop: "" } }
    : { working: "LIMIT", price: "", quantity: "", first: { type: "LIMIT_MAKER", price: "", stop: "" }, second: { type: "STOP_LOSS", price: "", stop: "" } };
}

/* The price and stop fields a pending type needs (Binance's names): a limit has a price, a stop
   has a trigger (stop), the -LIMIT types have both, and a market order has neither. */
export function legFields(type: PendingType): LegField[] {
  switch (type) {
    case "LIMIT":
    case "LIMIT_MAKER":
      return ["price"];
    case "MARKET":
      return [];
    case "STOP_LOSS":
    case "TAKE_PROFIT":
      return ["stop"];
    case "STOP_LOSS_LIMIT":
    case "TAKE_PROFIT_LIMIT":
      return ["stop", "price"];
  }
}

/* The problem key of each field the form requires, by field name ("working.price" and so on). A
   blank field says it is required; a text that is not a number says so. */
export function listProblems(kind: ListKind, values: ListValues): Map<string, string> {
  const found = new Map<string, string>();
  const need = (name: string, value: string) => {
    if (value === "") {
      found.set(name, "order.required");
    } else if (!isDecimal(value)) {
      found.set(name, "order.notNumber");
    }
  };
  need("working.price", values.price);
  need("working.quantity", values.quantity);
  const legs: [string, LegValues][] = kind === "OTO" ? [["pending", values.first]] : [["above", values.first], ["below", values.second]];
  for (const [name, leg] of legs) {
    for (const field of legFields(leg.type)) {
      need(`${name}.${field}`, leg[field]);
    }
  }
  return found;
}

function legBody(leg: LegValues, quantity: string): OrderListBody["pending"][number] {
  const fields = legFields(leg.type);
  return {
    type: leg.type,
    quantity,
    ...(fields.includes("price") ? { price: leg.price } : {}),
    ...(fields.includes("stop") ? { stop: leg.stop } : {}),
  };
}

/* The quantity of the pending legs. A buy's fee is taken in the bought coin, so a pending sell of
   the same quantity would not fit the fill: the pending legs take the fill after the higher of the
   maker and taker fees, rounded down to the step (the backend checks this). A sell's fee is in the
   quote coin, so the pending legs take the same quantity. */
export function pendingQuantityOf(
  side: "BUY" | "SELL",
  quantity: string,
  rates: { maker: string; taker: string },
  step: string,
): string {
  if (side === "SELL" || !isDecimal(quantity) || !isDecimal(rates.maker) || !isDecimal(rates.taker)) {
    return quantity;
  }
  const higher = compare(rates.maker, rates.taker) === 1 ? rates.maker : rates.taker;
  return roundDownToStep(multiply(quantity, subtract("1", higher)), step);
}

/* The request of an OTO or OTOCO. The pending legs take the pending quantity. */
export function listBody(
  kind: ListKind,
  side: "BUY" | "SELL",
  symbol: string,
  values: ListValues,
  pendingQuantity: string = values.quantity,
): OrderListBody {
  const pending =
    kind === "OTO"
      ? [legBody(values.first, pendingQuantity)]
      : [legBody(values.first, pendingQuantity), legBody(values.second, pendingQuantity)];
  return {
    symbol,
    side,
    list_type: kind,
    working: { type: values.working, quantity: values.quantity, price: values.price },
    pending,
  };
}
