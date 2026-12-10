/* The TWAP and VP forms' rules (F26 B1). The backend checks the notional, the duration against the
   minute slices, and the open-order limits; the form checks that the numbers are filled in and in
   the ranges Binance shows. A VP has an urgency and no duration of its own: its time limit is the
   duration (86,400 s by default, as Binance's VP). */
import type { AlgoOrderBody } from "../api/types";
import { isDecimal, isPositive } from "../money/decimal";
import type { AlgoKindName, AlgoOrder } from "../api/algos";

export type AlgoSideName = "BUY" | "SELL";
export type AlgoMarket = "spot" | "futures";
export type Urgency = "LOW" | "MEDIUM" | "HIGH";

export const ALGO_KINDS: readonly AlgoKindName[] = ["TWAP", "VP"];
export const URGENCIES: readonly Urgency[] = ["LOW", "MEDIUM", "HIGH"];
export const DURATION_MIN_S = 300;
export const DURATION_MAX_S = 86_400;

export interface AlgoValues {
  symbol: string;
  side: AlgoSideName;
  kind: AlgoKindName;
  market: AlgoMarket;
  quantity: string;
  duration: string;
  limitPrice: string;
  urgency: Urgency;
}

export const DEFAULT_ALGO_VALUES: AlgoValues = {
  symbol: "BTCUSDT",
  side: "BUY",
  kind: "TWAP",
  market: "spot",
  quantity: "",
  duration: "3600",
  limitPrice: "",
  urgency: "MEDIUM",
};

/* Binance's VP takes no limit price on spot; the futures VP and the TWAP take one. */
export function limitAllowed(values: Pick<AlgoValues, "kind" | "market">): boolean {
  return values.kind === "TWAP" || values.market === "futures";
}

/* The problem key of each field, or nothing when the form can be sent. */
export function algoProblems(values: AlgoValues): Map<string, string> {
  const found = new Map<string, string>();
  if (values.symbol.trim() === "") {
    found.set("symbol", "order.required");
  }
  if (values.quantity === "") {
    found.set("quantity", "order.required");
  } else if (!isDecimal(values.quantity) || !isPositive(values.quantity)) {
    found.set("quantity", "order.notNumber");
  }
  if (!/^\d+$/.test(values.duration)) {
    found.set("duration", "algo.durationInvalid");
  } else if (Number(values.duration) < DURATION_MIN_S || Number(values.duration) > DURATION_MAX_S) {
    found.set("duration", "algo.durationRange");
  }
  if (limitAllowed(values) && values.limitPrice !== "" && !isDecimal(values.limitPrice)) {
    found.set("limitPrice", "order.notNumber");
  }
  return found;
}

/* The request body: a VP sends its urgency and the duration as its time limit; a TWAP sends the
   duration only. A blank limit price is not sent (a market slice). */
export function algoBody(values: AlgoValues): AlgoOrderBody {
  const body: AlgoOrderBody = {
    symbol: values.symbol.trim().toUpperCase(),
    side: values.side,
    kind: values.kind,
    quantity: values.quantity,
    duration_s: Number(values.duration),
    market: values.market,
    reduce_only: false,
    position_side: "BOTH",
  };
  if (values.kind === "VP") {
    body.urgency = values.urgency;
  }
  if (limitAllowed(values) && values.limitPrice !== "") {
    body.limit_price = values.limitPrice;
  }
  return body;
}

/* The progress of an algo order: the executed share of its quantity, from 0 to 100. */
export function progressOf(order: Pick<AlgoOrder, "executed" | "quantity">): number {
  const total = Number(order.quantity);
  if (!(total > 0)) {
    return 0;
  }
  return Math.min(100, Math.max(0, (Number(order.executed) / total) * 100));
}
