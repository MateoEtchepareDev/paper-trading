/* The bot numbers as rows of label and text. Decimal strings from the API are formatted for the
   locale; a missing value shows as a dash. */
import type { TFunction } from "i18next";

import { formatPercent } from "../format/format";
import { formatDecimal } from "../money/decimal";
import type { BotNumbers, RebalanceLive } from "../api/bots";

export interface NumberRow {
  label: string;
  value: string;
}

export function decimalText(value: string | number | null | undefined, locale: string, t: TFunction): string {
  if (value === null || value === undefined || value === "") {
    return String(t("bots.none"));
  }
  try {
    return formatDecimal(String(value), locale);
  } catch {
    return String(value);
  }
}

export function durationText(ms: number, t: TFunction): string {
  const minutes = Math.floor(ms / 60_000);
  return String(t("bots.num.runtimeValue", { hours: Math.floor(minutes / 60), minutes: minutes % 60 }));
}

function row(label: string, value: string): NumberRow {
  return { label, value };
}

export function gridRows(numbers: BotNumbers, t: TFunction, locale: string): NumberRow[] {
  const apr = numbers.apr === null || numbers.apr === undefined ? String(t("bots.none")) : `${decimalText(numbers.apr, locale, t)}%`;
  return [
    row(String(t("bots.num.gridProfit")), decimalText(numbers.grid_profit, locale, t)),
    row(String(t("bots.num.floating")), decimalText(numbers.floating_pnl, locale, t)),
    row(String(t("bots.num.total")), decimalText(numbers.total_pnl, locale, t)),
    row(String(t("bots.num.apr")), apr),
    row(String(t("bots.num.runtime")), typeof numbers.runtime_ms === "number" ? durationText(numbers.runtime_ms, t) : String(t("bots.none"))),
    row(String(t("bots.num.matched")), String(numbers.matched_trades ?? t("bots.none"))),
  ];
}

export function dcaRows(numbers: BotNumbers, t: TFunction, locale: string): NumberRow[] {
  return [
    row(String(t("bots.num.rounds")), String(numbers.rounds_completed ?? t("bots.none"))),
    row(String(t("bots.num.average")), decimalText(numbers.average_entry, locale, t)),
    row(String(t("bots.num.dcaCount")), String(numbers.dca_filled ?? t("bots.none"))),
    row(String(t("bots.num.total")), decimalText(numbers.total_pnl, locale, t)),
  ];
}

export function rebalanceBacktestRows(numbers: BotNumbers, t: TFunction, locale: string): NumberRow[] {
  return [
    row(String(t("bots.num.final")), decimalText(numbers.final_value, locale, t)),
    row(String(t("bots.num.total")), decimalText(numbers.pnl, locale, t)),
    row(String(t("bots.num.vsHold")), decimalText(numbers.pnl_vs_hold, locale, t)),
    row(String(t("bots.num.rebalances")), String(numbers.rebalances ?? t("bots.none"))),
    row(String(t("bots.num.trades")), String(numbers.trades ?? t("bots.none"))),
  ];
}

function shareText(value: string | undefined, locale: string, t: TFunction): string {
  if (value === undefined) {
    return String(t("bots.none"));
  }
  return formatPercent(Number(value) / 100, locale, 1);
}

/* The live rebalance numbers: equity and P&L, the benchmark, the rebalances done, and each coin's
   target against its current share of the equity. */
export function rebalanceLiveRows(live: RebalanceLive, t: TFunction, locale: string): NumberRow[] {
  const rows = [
    row(String(t("bots.num.equity")), decimalText(live.equity, locale, t)),
    row(String(t("bots.num.total")), decimalText(live.pnl, locale, t)),
    row(String(t("bots.num.holdValue")), decimalText(live.hold_value, locale, t)),
    row(String(t("bots.num.vsHold")), decimalText(live.pnl_vs_hold, locale, t)),
    row(String(t("bots.num.rebalances")), String(live.rebalances)),
  ];
  for (const [coin, target] of Object.entries(live.targets)) {
    const current = live.current === null ? undefined : live.current[coin];
    const value = String(
      t("bots.num.share", { target: shareText(target, locale, t), current: shareText(current, locale, t) }),
    );
    rows.push(row(coin, value));
  }
  return rows;
}

export function rowsFor(kind: "grid" | "dca" | "rebalance", numbers: BotNumbers, t: TFunction, locale: string): NumberRow[] {
  if (kind === "grid") {
    return gridRows(numbers, t, locale);
  }
  if (kind === "dca") {
    return dcaRows(numbers, t, locale);
  }
  return rebalanceBacktestRows(numbers, t, locale);
}
