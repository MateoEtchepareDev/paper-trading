/* Two to ten runs side by side: the metrics, the differences in their requests, the best value per
   row, and the equity curves normalised to 100 at the start. Same endpoint as GET /api/runs/compare. */
import { useSearchParams, Link } from "react-router";
import { useTranslation } from "react-i18next";

import { useCompare, type CompareRow } from "../api/research";
import { EquityOverlay } from "../components/EquityOverlay";
import { ErrorNotice } from "../components/ErrorNotice";
import { useLanguage } from "../i18n/useLanguage";
import { metricText, parseIds, type Unit } from "../research/format";

type Key = keyof CompareRow;

const ROWS: readonly [Key, Unit, "max" | "none"][] = [
  ["status", "plain", "none"],
  ["strategy", "plain", "none"],
  ["total_return_pct", "pct", "max"],
  ["buy_and_hold_return_pct", "pct", "max"],
  ["max_drawdown_pct", "pct", "max"],
  ["sharpe", "ratio", "max"],
  ["round_trips", "count", "none"],
  ["deflated_sharpe", "ratio", "max"],
  ["attempts", "count", "none"],
];

function bestIndex(values: readonly (number | null)[]): number | null {
  let best: number | null = null;
  values.forEach((value, index) => {
    if (value === null) return;
    if (best === null || value > (values[best] ?? Number.NEGATIVE_INFINITY)) best = index;
  });
  return best;
}

export function ComparePage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const [params] = useSearchParams();
  const ids = parseIds(params.get("ids"));
  const compare = useCompare(ids);
  const rows = compare.data?.runs ?? [];

  if (ids.length < 2) {
    return (
      <section aria-labelledby="page-title">
        <h1 id="page-title">{t("nav.compare")}</h1>
        <p>{t("research.compare.pick")}</p>
        <Link to="/runs">{t("research.compare.toRuns")}</Link>
      </section>
    );
  }

  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{t("nav.compare")}</h1>
      {compare.isError ? <ErrorNotice error={compare.error} /> : null}
      {compare.data ? (
        <>
          {compare.data.differences.length > 0 ? (
            <section className="card research-differences" aria-labelledby="diff-title">
              <h2 id="diff-title" className="panel-title">{t("research.compare.differences")}</h2>
              <table className="research-differences-table">
                <thead>
                  <tr>
                    <th scope="col">{t("research.compare.field")}</th>
                    {rows.map((row) => (
                      <th key={row.run_id} scope="col">
                        {row.run_id}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {compare.data.difference_items.map((item) => (
                    <tr key={item.field}>
                      <th scope="row">{t(`research.compare.fields.${item.field}`)}</th>
                      {rows.map((row) => (
                        <td key={row.run_id}>{item.values[row.run_id] ?? t("research.missing")}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          ) : null}
          <div className="table-wrap">
            <table>
              <caption className="sr-only">{t("research.compare.table")}</caption>
              <thead>
                <tr>
                  <th scope="col">{t("research.compare.metric")}</th>
                  {rows.map((row) => (
                    <th key={row.run_id} scope="col" className="num">
                      <Link to={`/runs/${row.run_id}`}>{row.run_id}</Link>
                      {compare.data.best_by_sharpe === row.run_id ? (
                        <span className="hint"> {t("research.compare.bestSharpe")}</span>
                      ) : null}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {ROWS.map(([key, unit, rule]) => {
                  const numbers = rows.map((row) => {
                    const value = row[key];
                    return typeof value === "number" ? value : null;
                  });
                  const best = rule === "max" ? bestIndex(numbers) : null;
                  return (
                    <tr key={key}>
                      <th scope="row">{t(`research.metrics.${key}`)}</th>
                      {rows.map((row, index) => {
                        const value = row[key];
                        const text =
                          typeof value === "number"
                            ? metricText(value, unit, locale, t("research.missing"))
                            : value === null || value === undefined
                              ? t("research.missing")
                              : t(`research.status.${String(value)}`, { defaultValue: String(value) });
                        return (
                          <td key={row.run_id} className={best === index ? "num best" : "num"}>
                            {text}
                            {best === index ? <span className="sr-only"> ({t("research.compare.best")})</span> : null}
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      ) : null}
      {compare.data ? <EquityOverlay ids={ids} label={t("research.compare.chart")} /> : null}
    </section>
  );
}
