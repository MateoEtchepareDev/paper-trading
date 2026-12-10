/* The replay page's rules that do not need the server: the timeframes and speeds, the UTC times of
   the form, the start and order checks, and the keys. Speed is a client thing: play asks the server
   for one bar at a time, at this many bars per second. */
import type { StartReplayBody } from "../api/replay";
import { isDecimal, isPositive, type Decimal } from "../money/decimal";

export const REPLAY_TIMEFRAMES = ["1m", "5m", "15m", "1h", "4h", "1d"] as const;
export type ReplayTimeframe = (typeof REPLAY_TIMEFRAMES)[number];

export const REPLAY_SPEEDS = [0.5, 1, 2, 5, 10] as const;
export type ReplaySpeed = (typeof REPLAY_SPEEDS)[number];
export const DEFAULT_SPEED: ReplaySpeed = 1;

export const DEFAULT_SYMBOL = "BTCUSDT";
export const DEFAULT_WALLET = "10000";
export const DEFAULT_RANGE_DAYS = 30;

const DAY_MS = 86_400_000;

/* Milliseconds for a UTC time written as the form writes it (YYYY-MM-DDTHH:mm), or null. */
export function utcMs(local: string): number | null {
  if (local.trim() === "") return null;
  const withSeconds = /T\d{2}:\d{2}$/.test(local) ? `${local}:00Z` : `${local}Z`;
  const ms = Date.parse(withSeconds);
  return Number.isNaN(ms) ? null : ms;
}

/* The form's text for a UTC time in milliseconds. */
export function localOf(ms: number): string {
  return new Date(ms).toISOString().slice(0, 16);
}

/* The default end of a range: a fixed number of days after its start. */
export function defaultRangeEnd(startLocal: string): string {
  const start = utcMs(startLocal);
  return start === null ? "" : localOf(start + DEFAULT_RANGE_DAYS * DAY_MS);
}

export function speedInterval(speed: ReplaySpeed): number {
  return Math.round(1000 / speed);
}

export interface StartValues {
  symbol: string;
  timeframe: string;
  start: string;
  end: string;
  at: string;
  wallet: string;
}

/* The start body for the server, or the first problem with the form (a message key). */
export function startBody(
  values: StartValues,
  magnifier: boolean,
): { body: StartReplayBody } | { problem: string } {
  const symbol = values.symbol.trim().toUpperCase();
  if (symbol === "") return { problem: "replay.problemSymbol" };
  if (!(REPLAY_TIMEFRAMES as readonly string[]).includes(values.timeframe)) {
    return { problem: "replay.problemTimeframe" };
  }
  const start = utcMs(values.start);
  const end = utcMs(values.end);
  if (start === null || end === null || start >= end) return { problem: "replay.problemRange" };
  const atText = values.at.trim();
  const at = atText === "" ? undefined : utcMs(atText);
  if (at === null || (at !== undefined && (at < start || at >= end))) {
    return { problem: "replay.problemAt" };
  }
  if (!isDecimal(values.wallet) || !isPositive(values.wallet.trim())) {
    return { problem: "replay.problemWallet" };
  }
  const body: StartReplayBody = {
    symbol,
    timeframe: values.timeframe,
    start,
    end,
    initial_quote: Number(values.wallet.trim()),
    bar_magnifier: magnifier,
    ...(at === undefined ? {} : { at }),
  };
  return { body };
}

export interface OrderValues {
  side: "BUY" | "SELL";
  type: "MARKET" | "LIMIT";
  quantity: string;
  price: string;
}

export function orderProblem(values: OrderValues): string | null {
  if (!isDecimal(values.quantity) || !isPositive(values.quantity.trim())) return "replay.problemQuantity";
  if (values.type === "LIMIT" && (!isDecimal(values.price) || !isPositive(values.price.trim()))) {
    return "replay.problemPrice";
  }
  return null;
}

/* The order body for the server: a market order has no price. */
export function orderBody(values: OrderValues): { side: "BUY" | "SELL"; type: "MARKET" | "LIMIT"; quantity: Decimal; price?: Decimal } {
  const quantity = values.quantity.trim();
  if (values.type === "MARKET") return { side: values.side, type: "MARKET", quantity };
  return { side: values.side, type: "LIMIT", quantity, price: values.price.trim() };
}

/* Keys are not taken while the person types in a field or presses a button. */
export function isTyping(target: EventTarget | null): boolean {
  if (typeof HTMLElement === "undefined" || !(target instanceof HTMLElement)) return false;
  return target.isContentEditable || ["INPUT", "SELECT", "TEXTAREA", "BUTTON"].includes(target.tagName);
}

/* The key actions of a session: Space plays or pauses, the Right arrow steps one bar. */
export function keyAction(key: string): "toggle" | "step" | null {
  if (key === " " || key === "Spacebar") return "toggle";
  if (key === "ArrowRight") return "step";
  return null;
}
