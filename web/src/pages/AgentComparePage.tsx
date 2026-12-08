/* Compare the three modes on one symbol and period: strategy runs, trade sessions and supervisors
   in one sortable table, from the F34 API. Backtest history rows appear only when asked and are
   labelled as history. */
import { useMemo, useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { type CompareRow, useCompareModes } from "../api/agents";
import { DataTable, type Column } from "../components/DataTable";
import { ErrorNotice } from "../components/ErrorNotice";
import { formatDateTime, formatNumber } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";

const DAY = 86_400_000;

function dayStart(text: string): number {
  return Date.parse(`${text}T00:00:00Z`);
}

function isoDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

function numberOf(value: unknown): number | null {
  return typeof value === "number" ? value : null;
}

export function AgentComparePage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const [today] = useState(() => Date.now());
  const [symbol, setSymbol] = useState("BTCUSDT");
  const [from, setFrom] = useState(isoDay(today - 30 * DAY));
  const [to, setTo] = useState(isoDay(today));
  const [backtests, setBacktests] = useState(false);
  const [asked, setAsked] = useState<{ symbol: string; start: number; end: number; backtests: boolean } | null>(null);
  const compare = useCompareModes(
    asked?.symbol ?? "",
    asked?.start ?? 0,
    asked?.end ?? 0,
    asked?.backtests ?? false,
    asked !== null,
  );

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const start = dayStart(from);
    const end = dayStart(to) + DAY;
    if (symbol.trim() === "" || Number.isNaN(start) || Number.isNaN(end) || start >= end) {
      return;
    }
    setAsked({ symbol: symbol.trim().toUpperCase(), start, end, backtests });
  }

  const columns = useMemo<Column<CompareRow>[]>(
    () => [
      {
        key: "label",
        label: t("agents.compare.label"),
        value: (row) => row.label,
        render: (row) => (row.kind === "trade" || row.kind === "supervise" ? <Link to={`/agents/${encodeURIComponent(row.id)}`}>{row.label}</Link> : row.label),
      },
      {
        key: "kind",
        label: t("agents.compare.kind"),
        value: (row) => row.kind,
        render: (row) => (row.history ? t("agents.compare.history") : t(`agents.compare.kinds.${row.kind}`)),
      },
      {
        key: "start",
        label: t("agents.compare.start"),
        value: (row) => String(row.period.start).padStart(15, "0"),
        render: (row) => formatDateTime(row.period.start, locale),
      },
      {
        key: "return",
        label: t("agents.compare.return"),
        sort: "decimal",
        value: (row) => String(numberOf(row.return_pct) ?? 0),
        render: (row) => (numberOf(row.return_pct) === null ? t("agents.missing") : `${formatNumber(numberOf(row.return_pct) ?? 0, locale, 2)}%`),
        align: "end",
      },
      {
        key: "drawdown",
        label: t("agents.compare.drawdown"),
        sort: "decimal",
        value: (row) => String(numberOf(row.max_drawdown_pct) ?? 0),
        render: (row) => (numberOf(row.max_drawdown_pct) === null ? t("agents.missing") : `${formatNumber(numberOf(row.max_drawdown_pct) ?? 0, locale, 2)}%`),
        align: "end",
      },
      {
        key: "sharpe",
        label: t("agents.compare.sharpe"),
        sort: "decimal",
        value: (row) => String(numberOf(row.sharpe) ?? 0),
        render: (row) => (numberOf(row.sharpe) === null ? t("agents.missing") : formatNumber(numberOf(row.sharpe) ?? 0, locale, 2)),
        align: "end",
      },
      {
        key: "excess",
        label: t("agents.compare.excess"),
        sort: "decimal",
        value: (row) => String(numberOf(row.excess_pct) ?? 0),
        render: (row) => (numberOf(row.excess_pct) === null ? t("agents.missing") : `${formatNumber(numberOf(row.excess_pct) ?? 0, locale, 2)}%`),
        align: "end",
      },
      {
        key: "decisions",
        label: t("agents.compare.decisions"),
        sort: "decimal",
        value: (row) => String(row.decisions ?? 0),
        render: (row) => (row.decisions === null ? t("agents.missing") : String(row.decisions)),
        align: "end",
      },
      {
        key: "hit",
        label: t("agents.compare.hit"),
        sort: "decimal",
        value: (row) => String(row.hit_rate_4h_pct ?? 0),
        render: (row) => (row.hit_rate_4h_pct === null ? t("agents.missing") : `${row.hit_rate_4h_pct}%`),
        align: "end",
      },
    ],
    [locale, t],
  );

  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{t("agents.compare.title")}</h1>
      <form className="card research-form" aria-label={t("agents.compare.form")} onSubmit={submit}>
        <label className="field">
          <span>{t("agents.compare.symbol")}</span>
          <input value={symbol} onChange={(e) => setSymbol(e.target.value)} />
        </label>
        <label className="field">
          <span>{t("agents.compare.from")}</span>
          <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
        </label>
        <label className="field">
          <span>{t("agents.compare.to")}</span>
          <input type="date" value={to} onChange={(e) => setTo(e.target.value)} />
        </label>
        <label className="toggle">
          <input type="checkbox" checked={backtests} onChange={(e) => setBacktests(e.target.checked)} />
          <span>{t("agents.compare.backtests")}</span>
        </label>
        <button type="submit">{t("agents.compare.submit")}</button>
      </form>
      {compare.isError ? <ErrorNotice error={compare.error} /> : null}
      {compare.data !== undefined ? (
        <DataTable<CompareRow>
          caption={t("agents.compare.table")}
          columns={columns}
          rows={compare.data.rows}
          rowKey={(row) => `${row.kind}-${row.id}-${row.period.start}`}
          empty={t("agents.compare.empty")}
        />
      ) : null}
    </section>
  );
}
