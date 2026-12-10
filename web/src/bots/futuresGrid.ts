/* The Futures Grid bot's form (F26 B2): its settings in Binance's names, the request body of its
   preview, backtest and start, and its numbers. The backend checks every setting; the form checks
   that the required numbers are filled in. */
import type { TFunction } from "i18next";

import type { BotNumbers } from "../api/bots";
import { isDecimal, isPositive } from "../money/decimal";
import { decimalText, durationText, type NumberRow } from "./numbers";

export const FUTURES_DIRECTIONS = ["neutral", "long", "short"] as const;
export const FUTURES_MODES = ["arithmetic", "geometric"] as const;
export const FUTURES_ON_STOP = ["keep", "close"] as const;

export interface FuturesGridValues {
  symbol: string;
  timeframe: string;
  reference: string;
  start: string;
  end: string;
  direction: string;
  investment: string;
  leverage: string;
  lowerPrice: string;
  upperPrice: string;
  grids: string;
  mode: string;
  triggerPrice: string;
  upperStopPrice: string;
  lowerStopPrice: string;
  onStop: string;
}

export const DEFAULT_FUTURES_GRID: FuturesGridValues = {
  symbol: "BTCUSDT",
  timeframe: "1h",
  reference: "",
  start: "2026-01-01",
  end: "2026-03-31",
  direction: "neutral",
  investment: "1000",
  leverage: "5",
  lowerPrice: "54000",
  upperPrice: "66000",
  grids: "10",
  mode: "arithmetic",
  triggerPrice: "",
  upperStopPrice: "",
  lowerStopPrice: "",
  onStop: "keep",
};

/* The problem key of each field the form needs, or nothing. The backend checks the ranges. */
export function futuresGridProblems(values: FuturesGridValues): Map<string, string> {
  const found = new Map<string, string>();
  const decimal = (name: keyof FuturesGridValues) => {
    const value = values[name];
    if (value === "") {
      found.set(name, "order.required");
    } else if (!isDecimal(value) || !isPositive(value)) {
      found.set(name, "order.notNumber");
    }
  };
  decimal("investment");
  decimal("lowerPrice");
  decimal("upperPrice");
  if (values.symbol.trim() === "") {
    found.set("symbol", "order.required");
  }
  if (!/^\d+$/.test(values.grids)) {
    found.set("grids", "futuresGrid.gridsInvalid");
  }
  if (!/^\d+$/.test(values.leverage)) {
    found.set("leverage", "futuresGrid.leverageInvalid");
  }
  return found;
}

function optional(value: string): string | null {
  return value.trim() === "" ? null : value.trim();
}

/* The settings sent as params, in the backend's names. Blank optional prices are null. */
export function futuresGridParams(values: FuturesGridValues): Record<string, unknown> {
  return {
    direction: values.direction,
    investment: values.investment.trim(),
    leverage: Number(values.leverage),
    lower_price: values.lowerPrice.trim(),
    upper_price: values.upperPrice.trim(),
    grids: Number(values.grids),
    mode: values.mode,
    trigger_price: optional(values.triggerPrice),
    upper_stop_price: optional(values.upperStopPrice),
    lower_stop_price: optional(values.lowerStopPrice),
    on_stop: values.onStop,
  };
}

/* The numbers of a running or backtested futures grid, as rows. */
export function futuresGridRows(numbers: BotNumbers, t: TFunction, locale: string): NumberRow[] {
  const text = (key: string) => decimalText(numbers[key] as string | number | null | undefined, locale, t);
  const runtime = typeof numbers.runtime_ms === "number" ? durationText(numbers.runtime_ms, t) : String(t("bots.none"));
  return [
    { label: String(t("futuresGrid.num.gridProfit")), value: text("grid_profit") },
    { label: String(t("futuresGrid.num.floatingPnl")), value: text("floating_pnl") },
    { label: String(t("futuresGrid.num.totalPnl")), value: text("total_pnl") },
    { label: String(t("futuresGrid.num.apr")), value: text("apr") },
    { label: String(t("futuresGrid.num.runtime")), value: runtime },
    { label: String(t("futuresGrid.num.matched")), value: String(numbers.matched_trades ?? t("bots.none")) },
    { label: String(t("futuresGrid.num.position")), value: text("position") },
    { label: String(t("futuresGrid.num.liquidation")), value: text("liquidation_price") },
  ];
}
