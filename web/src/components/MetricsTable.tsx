/* The metrics of a run in groups (design.md section 9). Values are the API's numbers, formatted
   for the language; each name and help text is translated. The trade statistics are split into
   All, Long and Short columns. */
import { useTranslation } from "react-i18next";

import type { Metrics, TradeStats } from "../api/research";
import { useLanguage } from "../i18n/useLanguage";
import { metricText, type Unit } from "../research/format";

type Key = keyof Metrics;
type StatKey = keyof TradeStats;

const GROUPS: readonly { id: string; rows: readonly [Key, Unit][] }[] = [
  {
    id: "returns",
    rows: [
      ["total_return_pct", "pct"],
      ["buy_and_hold_return_pct", "pct"],
      ["annual_return_pct", "pct"],
      ["final_equity", "plain"],
      ["net_profit", "plain"],
      ["fees_paid", "plain"],
    ],
  },
  {
    id: "risk",
    rows: [
      ["max_drawdown_pct", "pct"],
      ["max_drawdown_duration_days", "plain"],
      ["annual_volatility_pct", "pct"],
      ["max_run_up_pct", "pct"],
      ["sharpe", "ratio"],
      ["sortino", "ratio"],
      ["calmar", "ratio"],
    ],
  },
  {
    id: "exposure",
    rows: [
      ["time_in_market_pct", "pct"],
      ["max_position_qty", "plain"],
      ["max_position_value", "plain"],
    ],
  },
  {
    id: "benchmark",
    rows: [
      ["alpha_annual_pct", "pct"],
      ["beta", "ratio"],
      ["correlation", "ratio"],
    ],
  },
  {
    id: "significance",
    rows: [
      ["deflated_sharpe", "ratio"],
      ["psr", "ratio"],
      ["t_stat", "ratio"],
      ["return_ci_low_pct", "pct"],
      ["return_ci_high_pct", "pct"],
      ["attempts", "count"],
    ],
  },
];

const SPLIT: readonly [StatKey, Unit][] = [
  ["trades", "count"],
  ["win_rate_pct", "pct"],
  ["profit_factor", "ratio"],
  ["expectancy", "plain"],
  ["avg_win", "plain"],
  ["avg_loss", "plain"],
  ["win_loss_ratio", "ratio"],
  ["largest_win", "plain"],
  ["largest_loss", "plain"],
  ["worst_losing_streak", "count"],
];

export function MetricsTable({ metrics }: { metrics: Metrics }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const missing = t("research.missing");
  const columns = [
    { id: "all", stats: metrics.trades_all },
    { id: "long", stats: metrics.trades_long },
    { id: "short", stats: metrics.trades_short },
  ] as const;
  return (
    <div className="metric-groups">
      {GROUPS.map((group) => (
        <table key={group.id} className="metric-table">
          <caption className="panel-title">{t(`research.metricGroups.${group.id}`)}</caption>
          <tbody>
            {group.rows.map(([key, unit]) => (
              <tr key={key}>
                <th scope="row" title={t(`research.metricHelp.${key}`)}>
                  {t(`research.metrics.${key}`)}
                </th>
                <td className="num">{metricText(metrics[key] as number | null, unit, locale, missing)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ))}
      <table className="metric-table trade-split">
        <caption className="panel-title">{t("research.metricGroups.trades")}</caption>
        <thead>
          <tr>
            <th scope="col">{t("research.metrics.split.metric")}</th>
            {columns.map((column) => (
              <th key={column.id} scope="col" className="num">
                {t(`research.metrics.split.${column.id}`)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {SPLIT.map(([key, unit]) => (
            <tr key={key}>
              <th scope="row" title={t(`research.metricHelp.${key}`)}>
                {t(`research.metrics.${key}`)}
              </th>
              {columns.map((column) => (
                <td key={column.id} className="num">
                  {metricText(column.stats[key] as number | null, unit, locale, missing)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
