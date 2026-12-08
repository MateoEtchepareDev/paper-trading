/* The heatmap of a two-parameter sweep, in plain HTML: a real table with row and column headers.
   Each cell is focusable and its accessible name carries the two values and the result. A cell
   with a result links to its run; a failed or missing cell is an empty, focusable cell. The colour
   scale has a legend, and the isolated-peak warning sits above the table. */
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import type { SweepHeatmap as Heatmap, SweepRowView } from "../../api/sweeps";
import { metricText, type Unit } from "../../research/format";
import { runAt } from "../../sweeps/cells";
import { legendGradient, scaleFraction, tint } from "../../sweeps/scale";

interface Props {
  heatmap: Heatmap;
  rows: readonly SweepRowView[];
  unit: Unit;
  locale: string;
  metricLabel: string;
  warning: string | null;
}

export function SweepHeatmap({ heatmap, rows, unit, locale, metricLabel, warning }: Props) {
  const { t } = useTranslation();
  const missing = t("sweeps.heatmap.none");
  const cells = heatmap.cells.flat().filter((value): value is number => value !== null);
  const min = cells.length ? Math.min(...cells) : 0;
  const max = cells.length ? Math.max(...cells) : 0;
  const xName = heatmap.x.name;
  const yName = heatmap.y?.name ?? "";
  const yValues = heatmap.y ? heatmap.y.values : [null];

  return (
    <section className="sweep-heatmap" aria-labelledby="sweep-heatmap-title">
      <h2 id="sweep-heatmap-title" className="panel-title">
        {t("sweeps.heatmap.title", { metric: metricLabel })}
      </h2>
      {warning ? (
        <p className="notice sweep-warning" role="note">
          {warning}
        </p>
      ) : null}
      <div className="heat-legend">
        <span>{metricText(min, unit, locale, missing)}</span>
        <span className="heat-bar" style={{ background: legendGradient() }} aria-hidden="true" />
        <span>{metricText(max, unit, locale, missing)}</span>
        <span className="hint">{t("sweeps.heatmap.legend")}</span>
      </div>
      <div className="table-wrap">
        <table className="heatmap">
          <caption className="sr-only">
            {t("sweeps.heatmap.caption", { metric: metricLabel, x: xName, y: yName || t("sweeps.heatmap.none") })}
          </caption>
          <thead>
            <tr>
              <th scope="col">{yName ? `${yName} → ${xName}` : xName}</th>
              {heatmap.x.values.map((xValue) => (
                <th scope="col" key={String(xValue)}>
                  {String(xValue)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {yValues.map((yValue, row) => (
              <tr key={String(yValue)}>
                <th scope="row">{yName ? String(yValue) : ""}</th>
                {heatmap.x.values.map((xValue, column) => {
                  const value = heatmap.cells[row]?.[column] ?? null;
                  const label = cellLabel(t, { xName, xValue, yName, yValue, value, unit, locale });
                  if (value === null) {
                    return (
                      <td key={column} tabIndex={0} aria-label={label} className="heat-empty">
                        {"—"}
                      </td>
                    );
                  }
                  const runId =
                    heatmap.run_ids?.[row]?.[column] ??
                    runAt(rows, xName, xValue, heatmap.y?.name ?? null, yValue, value);
                  const text = metricText(value, unit, locale, missing);
                  const style = { background: tint(scaleFraction(value, min, max)) };
                  return (
                    <td key={column} style={style} className="heat-cell">
                      {runId ? (
                        <Link to={`/runs/${encodeURIComponent(runId)}`} aria-label={label} title={label}>
                          {text}
                        </Link>
                      ) : (
                        <span tabIndex={0} aria-label={label} title={label}>
                          {text}
                        </span>
                      )}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function cellLabel(
  t: TFunction,
  cell: {
    xName: string;
    xValue: unknown;
    yName: string;
    yValue: unknown;
    value: number | null;
    unit: Unit;
    locale: string;
  },
): string {
  const place = cell.yName
    ? String(t("sweeps.heatmap.place2", { x: cell.xName, xv: String(cell.xValue), y: cell.yName, yv: String(cell.yValue) }))
    : String(t("sweeps.heatmap.place1", { x: cell.xName, xv: String(cell.xValue) }));
  if (cell.value === null) {
    return String(t("sweeps.heatmap.emptyCell", { place }));
  }
  const value = metricText(cell.value, cell.unit, cell.locale, "");
  return String(t("sweeps.heatmap.valueCell", { place, value }));
}
