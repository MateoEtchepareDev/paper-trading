/* The ranked table of a sweep: one row per combination, the parameter values, the metric, the
   total return, the guard's warnings and the run. Headers sort the rows; the order from the API
   (by the chosen metric) is the default. Missing results sort last in either direction. */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import type { SweepRowView } from "../../api/sweeps";
import { metricText, type Unit } from "../../research/format";
import { sortRows, type SortKey, type SortState } from "../../sweeps/sort";

const PERCENT: Unit = "pct";

function paramOf(row: SweepRowView, name: string): unknown {
  return row.params[name];
}

interface Props {
  rows: readonly SweepRowView[];
  paramNames: readonly string[];
  metricLabel: string;
  unit: Unit;
  locale: string;
  caption: string;
}

export function SweepTable({ rows, paramNames, metricLabel, unit, locale, caption }: Props) {
  const { t } = useTranslation();
  const [sort, setSort] = useState<SortState | null>(null);
  const shown = sort ? sortRows(rows, sort) : rows;
  const missing = String(t("sweeps.table.none"));

  function toggle(key: SortKey) {
    setSort((current) => {
      if (current?.key === key) {
        return { key, direction: current.direction === "ascending" ? "descending" : "ascending" };
      }
      return { key, direction: "ascending" };
    });
  }

  const headers: { key: SortKey; label: string }[] = [
    { key: "rank", label: String(t("sweeps.table.rank")) },
    ...paramNames.map((name) => ({ key: `param:${name}` as SortKey, label: name })),
    { key: "score", label: metricLabel },
    { key: "total_return", label: String(t("sweeps.table.totalReturn")) },
  ];

  function ariaSort(key: SortKey): "ascending" | "descending" | "none" {
    if (sort?.key !== key) return "none";
    return sort.direction;
  }

  return (
    <div className="table-wrap">
      <table className="sweep-table">
        <caption className="sr-only">{caption}</caption>
        <thead>
          <tr>
            {headers.map((header) => (
              <th key={header.key} scope="col" aria-sort={ariaSort(header.key)}>
                <button type="button" className="sort" onClick={() => toggle(header.key)}>
                  {header.label}
                  <span className={`sort-mark ${sort?.key === header.key ? sort.direction : ""}`} aria-hidden="true" />
                </button>
              </th>
            ))}
            <th scope="col">{String(t("sweeps.table.warnings"))}</th>
            <th scope="col">{String(t("sweeps.table.run"))}</th>
          </tr>
        </thead>
        <tbody>
          {shown.length === 0 ? (
            <tr>
              <td colSpan={headers.length + 2} className="empty">
                {String(t("sweeps.table.empty"))}
              </td>
            </tr>
          ) : (
            shown.map((row) => (
              <tr key={row.run_id}>
                <td className="num">{row.rank ?? "—"}</td>
                {paramNames.map((name) => (
                  <td key={name} className="num">
                    {String(paramOf(row, name))}
                  </td>
                ))}
                <td className="num">
                  {row.score === null ? (
                    <span title={row.error ?? undefined}>{String(t(`sweeps.table.status.${row.status}`, { defaultValue: row.status }))}</span>
                  ) : (
                    metricText(row.score, unit, locale, missing)
                  )}
                </td>
                <td className="num">{metricText(row.total_return_pct, PERCENT, locale, missing)}</td>
                <td className="num">{row.warnings.length}</td>
                <td>
                  <Link to={`/runs/${encodeURIComponent(row.run_id)}`}>{row.run_id}</Link>
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </div>
  );
}
