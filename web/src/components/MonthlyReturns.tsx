/* Monthly returns as a year-by-month grid with a yearly column. Values are the API's percentages,
   formatted for the language; gains and losses use the theme's up and down tokens. */
import { useTranslation } from "react-i18next";

import type { MonthReturn, YearReturn } from "../api/research";
import { useLanguage } from "../i18n/useLanguage";
import { metricText } from "../research/format";

const MONTHS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
const PCT = "pct" as const;

function tone(value: number | undefined): string {
  if (value === undefined) {
    return "num";
  }
  return value >= 0 ? "num gain" : "num loss";
}

export function MonthlyReturns({
  months,
  years,
}: {
  months: readonly MonthReturn[];
  years: readonly YearReturn[];
}) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const missing = t("research.missing");
  const monthName = new Intl.DateTimeFormat(locale, { month: "short", timeZone: "UTC" });

  const byYear = new Map<number, Map<number, number>>();
  for (const row of months) {
    const cells = byYear.get(row.year) ?? new Map<number, number>();
    cells.set(row.month, row.return_pct);
    byYear.set(row.year, cells);
  }
  const yearly = new Map(years.map((row) => [row.year, row.return_pct]));
  const yearsShown = [...new Set([...byYear.keys(), ...yearly.keys()])].sort((a, b) => a - b);
  if (yearsShown.length === 0) {
    return <p className="hint">{t("research.monthly.none")}</p>;
  }

  return (
    <div className="table-wrap" role="region" tabIndex={0} aria-label={t("research.monthly.title")}>
      <table className="monthly">
        <caption className="panel-title">{t("research.monthly.title")}</caption>
        <thead>
          <tr>
            <th scope="col">{t("research.monthly.year")}</th>
            {MONTHS.map((month) => (
              <th key={month} scope="col" className="num">
                {monthName.format(Date.UTC(2026, month - 1, 1))}
              </th>
            ))}
            <th scope="col" className="num">
              {t("research.monthly.yearly")}
            </th>
          </tr>
        </thead>
        <tbody>
          {yearsShown.map((year) => {
            const cells = byYear.get(year);
            const total = yearly.get(year);
            return (
              <tr key={year}>
                <th scope="row">{year}</th>
                {MONTHS.map((month) => {
                  const value = cells?.get(month);
                  return (
                    <td key={month} className={tone(value)}>
                      {metricText(value ?? null, PCT, locale, missing)}
                    </td>
                  );
                })}
                <td className={tone(total)}>{metricText(total ?? null, PCT, locale, missing)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
