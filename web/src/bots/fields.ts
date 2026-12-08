/* The preset bots' form fields, their defaults, and the backend's errors mapped to the fields they
   name. The backend names each error by the setting it is about (details keys, or details.location),
   and every error that names no field of the form goes to the general notice. The backend's
   messages are English, so the text shown at a field is translated from the shape of the message. */
import type { TFunction } from "i18next";

import { ApiError } from "../api/client";

export type BotKind = "grid" | "dca" | "rebalance";
export const BOT_KINDS = ["grid", "dca", "rebalance"] as const;

export const GRID_FIELDS = [
  "investment",
  "lower_price",
  "upper_price",
  "grids",
  "mode",
  "trigger_price",
  "stop_loss",
  "take_profit",
  "sell_base_on_stop",
] as const;

export const DCA_FIELDS = [
  "base_order",
  "dca_order",
  "price_deviation",
  "max_dca_orders",
  "deviation_multiplier",
  "dca_size_multiplier",
  "take_profit",
  "take_profit_type",
  "trailing_pct",
  "stop_loss",
  "trigger_price",
  "lower_price",
  "upper_price",
  "cooldown_s",
] as const;

export const REBALANCE_FIELDS = [
  "quote",
  "investment",
  "coins",
  "trigger_type",
  "threshold",
  "interval",
  "stop_loss",
  "take_profit",
  "sell_all_on_stop",
] as const;

/* Settings sent inside params, and the fields that belong to the form around them. */
export const FIELDS_BY_KIND: Record<BotKind, readonly string[]> = {
  grid: GRID_FIELDS,
  dca: DCA_FIELDS,
  rebalance: REBALANCE_FIELDS,
};

export const FORM_FIELDS = ["symbol", "timeframe", "reference_price", "start", "end", "initial_quote"] as const;
const BOOLEAN_FIELDS: readonly string[] = ["sell_base_on_stop", "sell_all_on_stop"];
export const MAX_COINS = 10;
export const MIN_COINS = 2;

export interface CoinRow {
  coin: string;
  allocation: string;
}

export const DEFAULTS: Record<BotKind, Record<string, string>> = {
  grid: {
    investment: "1000",
    lower_price: "54000",
    upper_price: "66000",
    grids: "10",
    mode: "arithmetic",
    trigger_price: "",
    stop_loss: "",
    take_profit: "",
    sell_base_on_stop: "false",
  },
  dca: {
    base_order: "100",
    dca_order: "100",
    price_deviation: "1",
    max_dca_orders: "5",
    deviation_multiplier: "1",
    dca_size_multiplier: "1",
    take_profit: "1",
    take_profit_type: "fixed",
    trailing_pct: "",
    stop_loss: "",
    trigger_price: "",
    lower_price: "",
    upper_price: "",
    cooldown_s: "60",
  },
  rebalance: {
    quote: "USDT",
    investment: "1000",
    trigger_type: "threshold",
    threshold: "5",
    interval: "1d",
    stop_loss: "",
    take_profit: "",
    sell_all_on_stop: "false",
  },
};

export const DEFAULT_COINS: CoinRow[] = [
  { coin: "BTC", allocation: "50" },
  { coin: "ETH", allocation: "50" },
];

export interface FormValues {
  symbol: string;
  timeframe: string;
  reference_price: string;
  start: string;
  end: string;
  initial_quote: string;
}

export const DEFAULT_FORM: FormValues = {
  symbol: "BTCUSDT",
  timeframe: "1h",
  reference_price: "60000",
  start: "2026-01-01",
  end: "2026-03-31",
  initial_quote: "10000",
};

/* The settings as the backend takes them: blank fields are left out (the default applies), and
   the switches are booleans. Decimals stay strings, which the backend reads exactly. */
export function paramsOf(kind: BotKind, values: Record<string, string>, coins: CoinRow[]): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const name of FIELDS_BY_KIND[kind]) {
    if (name === "coins") {
      continue;
    }
    const text = (values[name] ?? "").trim();
    if (text !== "") {
      out[name] = BOOLEAN_FIELDS.includes(name) ? text === "true" : text;
    }
  }
  if (kind === "rebalance") {
    out.coins = coins
      .filter((row) => row.coin.trim() !== "")
      .map((row) => ({ coin: row.coin.trim(), allocation: row.allocation.trim() }));
  }
  return out;
}

export function knownFields(kind: BotKind): string[] {
  return [...FIELDS_BY_KIND[kind], ...FORM_FIELDS];
}

export interface SplitErrors {
  fields: Record<string, string>;
  general: boolean;
}

/* The backend's field messages are "message. hint": only the message is kept here, the hint is
   shown from the web app's own help text. */
function messageOf(text: string): string {
  return text.split(". ")[0] ?? text;
}

export function splitErrors(error: unknown, known: readonly string[]): SplitErrors {
  if (!(error instanceof ApiError)) {
    return { fields: {}, general: true };
  }
  const fields: Record<string, string> = {};
  let general = false;
  for (const [key, value] of Object.entries(error.details)) {
    if (key === "location") {
      continue;
    }
    if (known.includes(key)) {
      fields[key] = messageOf(value);
    } else {
      general = true;
    }
  }
  const location = error.details.location;
  if (location !== undefined) {
    if (known.includes(location)) {
      fields[location] ??= messageOf(error.message);
    } else {
      general = true;
    }
  }
  if (Object.keys(fields).length === 0) {
    general = true;
  }
  return { fields, general };
}

const PLAIN_RULES: [RegExp, string][] = [
  [/^must be a number$/, "bots.msg.number"],
  [/^must be a whole number$/, "bots.msg.whole"],
  [/^is required$/, "bots.msg.required"],
  [/^must be true or false$/, "bots.msg.boolean"],
  [/^must be a currency code$/, "bots.msg.currency"],
  [/^(must be a list of|each coin must be)/, "bots.msg.coinList"],
  [/^bad coin code/, "bots.msg.coinCode"],
  [/needs an allocation above 0$/, "bots.msg.allocation"],
  [/^a coin is listed twice$/, "bots.msg.coinTwice"],
  [/^must be above the lower price$/, "bots.msg.aboveLower"],
  [/^must be below the lower price$/, "bots.msg.belowLower"],
  [/^must be above the upper price$/, "bots.msg.aboveUpper"],
  [/^must be between the lower and upper price$/, "bots.msg.between"],
  [/^must be above 0$/, "bots.msg.positive"],
  [/^needed with a trailing take profit$/, "bots.msg.trailing"],
];

const VALUE_RULES: [RegExp, string, (m: RegExpMatchArray) => Record<string, string>][] = [
  [/^(.+) is below (.+)$/, "bots.msg.below", (m) => ({ value: m[1] ?? "", min: m[2] ?? "" })],
  [/^(.+) is above (.+)$/, "bots.msg.above", (m) => ({ value: m[1] ?? "", max: m[2] ?? "" })],
  [/^(\d+) coins; need (\d+) to (\d+)$/, "bots.msg.coinCount", (m) => ({ count: m[1] ?? "", min: m[2] ?? "", max: m[3] ?? "" })],
  [/^allocations sum to (.+), not 100$/, "bots.msg.sum", (m) => ({ sum: m[1] ?? "" })],
  [/^(.+) is not one of (.+)$/, "bots.msg.oneOf", (m) => ({ value: m[1] ?? "", choices: m[2] ?? "" })],
];

/* The text of a backend field message in the chosen language. Unknown shapes get a generic line. */
export function fieldMessage(message: string, t: TFunction): string {
  for (const [pattern, key] of PLAIN_RULES) {
    if (pattern.test(message)) {
      return String(t(key));
    }
  }
  for (const [pattern, key, values] of VALUE_RULES) {
    const match = message.match(pattern);
    if (match) {
      return String(t(key, values(match)));
    }
  }
  return String(t("bots.msg.check"));
}

const WARNINGS: Record<string, string> = {
  "the price is outside the range: nothing is placed until it returns": "bots.warn.outside",
};

export function warningText(text: string, t: TFunction): string {
  return String(t(WARNINGS[text] ?? "bots.warn.other"));
}
