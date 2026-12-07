/* Text for the research pages: metric values from the API (JSON numbers, formatted only here),
   the Python highlighter for the strategy code view, and the chart colours from the theme tokens. */
import { formatNumber } from "../format/format";

export type Unit = "pct" | "ratio" | "count" | "plain";

export function metricText(
  value: number | null | undefined,
  unit: Unit,
  locale: string,
  missing: string,
): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return missing;
  }
  if (unit === "pct") {
    return `${formatNumber(value, locale, 2)}%`;
  }
  if (unit === "count") {
    return formatNumber(value, locale, 0);
  }
  return formatNumber(value, locale, unit === "ratio" ? 3 : 2);
}

export function runLabel(strategy: string | null, version: number | null, symbol: string, timeframe: string): string {
  const name = strategy === null ? "code" : `${strategy}@${version ?? 0}`;
  return `${name} ${symbol} ${timeframe}`;
}

/* Drawdown in percent below the running peak, for drawing only. */
export interface TimedValue {
  time: number;
  value: number;
}

export function drawdownSeries(points: readonly TimedValue[]): TimedValue[] {
  let peak = Number.NEGATIVE_INFINITY;
  return points.map((point) => {
    peak = Math.max(peak, point.value);
    const drop = peak > 0 ? ((point.value - peak) / peak) * 100 : 0;
    return { time: point.time, value: drop };
  });
}

/* The asset a symbol is priced in: the longest known asset that the symbol ends with. */
export function quoteAssetOf(symbol: string, assets: readonly string[]): string {
  const matches = assets.filter((asset) => asset !== "" && symbol.endsWith(asset) && symbol !== asset);
  const best = matches.reduce((longest, asset) => (asset.length > longest.length ? asset : longest), "");
  return best === "" ? "USDT" : best;
}

export function normalisedSeries(points: readonly { time: number; equity: string }[]) {
  const first = points[0] === undefined ? 0 : Number(points[0].equity);
  return points.map((p) => ({
    time: p.time / 1000,
    value: first > 0 ? (Number(p.equity) / first) * 100 : 100,
  }));
}

export function runtimeMinutes(run: { created: number; ended: number | null }, now: number): number {
  const end = run.ended ?? now;
  return Math.max(0, Math.floor((end - run.created) / 60_000));
}

export function parseIds(text: string | null): string[] {
  if (text === null) {
    return [];
  }
  const seen = new Set<string>();
  for (const part of text.split(",")) {
    const id = part.trim();
    if (id !== "") {
      seen.add(id);
    }
  }
  return [...seen];
}
