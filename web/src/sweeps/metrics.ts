/* The metrics a sweep can rank and colour by (the API's METRICS), and how each one is shown. */
import type { Unit } from "../research/format";

export const SWEEP_METRICS = [
  "total_return",
  "sharpe",
  "sortino",
  "calmar",
  "max_drawdown",
  "profit_factor",
  "win_rate",
  "round_trips",
  "deflated_sharpe",
] as const;

export type SweepMetric = (typeof SWEEP_METRICS)[number];

const UNITS: Record<SweepMetric, Unit> = {
  total_return: "pct",
  sharpe: "ratio",
  sortino: "ratio",
  calmar: "ratio",
  max_drawdown: "pct",
  profit_factor: "ratio",
  win_rate: "pct",
  round_trips: "count",
  deflated_sharpe: "ratio",
};

export function metricUnit(metric: string): Unit {
  return UNITS[metric as SweepMetric] ?? "plain";
}

export function isSweepMetric(metric: string): metric is SweepMetric {
  return (SWEEP_METRICS as readonly string[]).includes(metric);
}
