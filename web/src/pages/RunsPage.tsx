/* Saved backtests: filters, sorting by any metric, paging, the guard columns, a New backtest form
   and a selection of 2 to 10 runs that opens Compare. Same rules and rows as GET /api/runs. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate, useSearchParams } from "react-router";

import { useRuns, type RunFilters, type RunRow } from "../api/research";
import { ErrorNotice } from "../components/ErrorNotice";
import { BacktestForm } from "../components/BacktestForm";
import { Pager } from "../components/Pager";
import { useLanguage } from "../i18n/useLanguage";
import { metricText, runLabel, type Unit } from "../research/format";
import { RUN_PAGE, RUN_STATUSES, TIMEFRAME_OPTIONS } from "../research/options";
import { MIN_COMPARE, MAX_COMPARE } from "../research/limits";

interface Column {
  key: string;
  sort?: string;
  unit?: Unit;
  value: (row: RunRow) => number | null;
}

const PLAIN: Unit = "plain";

const METRIC_COLUMNS: Column[] = [
  { key: "total_return_pct", sort: "total_return", unit: "pct", value: (r) => r.total_return_pct },
  { key: "sharpe", sort: "sharpe", unit: "ratio", value: (r) => r.sharpe },
  { key: "sortino", sort: "sortino", unit: "ratio", value: (r) => r.sortino },
  { key: "calmar", sort: "calmar", unit: "ratio", value: (r) => r.calmar },
  { key: "max_drawdown_pct", sort: "max_drawdown", unit: "pct", value: (r) => r.max_drawdown_pct },
  { key: "profit_factor", sort: "profit_factor", unit: "ratio", value: (r) => r.profit_factor },
  { key: "win_rate_pct", sort: "win_rate", unit: "pct", value: (r) => r.win_rate_pct },
  { key: "round_trips", sort: "round_trips", unit: "count", value: (r) => r.round_trips },
  { key: "deflated_sharpe", sort: "deflated_sharpe", unit: "ratio", value: (r) => r.deflated_sharpe },
];

function initialFilters(params: URLSearchParams): RunFilters {
  const minimum = Number(params.get("min_round_trips") ?? "");
  return {
    symbol: params.get("symbol") ?? undefined,
    timeframe: params.get("timeframe") ?? undefined,
    strategy: params.get("strategy") ?? undefined,
    status: params.get("status") ?? undefined,
    minRoundTrips: Number.isFinite(minimum) && minimum > 0 ? minimum : undefined,
    sort: "created",
    descending: true,
    limit: RUN_PAGE,
    offset: 0,
  };
}

export function RunsPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const navigate = useNavigate();
  const [search] = useSearchParams();
  const [filters, setFilters] = useState<RunFilters>(() => initialFilters(search));
  const [draft, setDraft] = useState(filters);
  const [chosen, setChosen] = useState<string[]>([]);
  const [formOpen, setFormOpen] = useState(search.get("new") === "1");
  const runs = useRuns(filters);
  const rows = runs.data?.runs ?? [];

  function applyFilters(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setFilters({ ...draft, offset: 0 });
  }

  function sortBy(column: Column) {
    if (column.sort === undefined) return;
    setFilters((current) => {
      if (current.sort === column.sort) {
        return { ...current, descending: !current.descending, offset: 0 };
      }
      return { ...current, sort: column.sort ?? "created", descending: true, offset: 0 };
    });
  }

  function toggle(id: string) {
    setChosen((current) => {
      if (current.includes(id)) return current.filter((item) => item !== id);
      return current.length >= MAX_COMPARE ? current : [...current, id];
    });
  }

  const prefill = {
    strategy: search.get("strategy") ?? undefined,
    symbol: search.get("symbol") ?? undefined,
    timeframe: search.get("timeframe") ?? undefined,
    params: search.get("params") ?? undefined,
  };

  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{t("nav.runs")}</h1>
      <div className="toolbar">
        <Link className="ghost" to="/sweeps">
          {t("sweeps.list.link")}
        </Link>
        <button type="button" className="ghost" aria-expanded={formOpen} onClick={() => setFormOpen(!formOpen)}>
          {t("research.runs.newBacktest")}
        </button>
        <button
          type="button"
          className="submit buy"
          disabled={chosen.length < MIN_COMPARE}
          onClick={() => navigate(`/compare?ids=${chosen.join(",")}`)}
        >
          {t("research.runs.compare", { count: chosen.length })}
        </button>
      </div>
      {formOpen ? (
        <BacktestForm
          prefill={prefill}
          onStarted={(run) => navigate(`/runs/${run.run_id}`)}
        />
      ) : null}
      <form className="filters" aria-label={t("research.runs.filters")} onSubmit={applyFilters}>
        <label className="field">
          <span>{t("research.runs.strategy")}</span>
          <input value={draft.strategy ?? ""} onChange={(e) => setDraft({ ...draft, strategy: e.target.value || undefined })} />
        </label>
        <label className="field">
          <span>{t("research.form.symbol")}</span>
          <input value={draft.symbol ?? ""} onChange={(e) => setDraft({ ...draft, symbol: e.target.value || undefined })} />
        </label>
        <label className="field">
          <span>{t("research.form.timeframe")}</span>
          <select value={draft.timeframe ?? ""} onChange={(e) => setDraft({ ...draft, timeframe: e.target.value || undefined })}>
            <option value="">{t("research.runs.any")}</option>
            {TIMEFRAME_OPTIONS.map((id) => (
              <option key={id} value={id}>{t(`timeframes.${id}`)}</option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>{t("research.runs.status")}</span>
          <select value={draft.status ?? ""} onChange={(e) => setDraft({ ...draft, status: e.target.value || undefined })}>
            <option value="">{t("research.runs.any")}</option>
            {RUN_STATUSES.map((id) => (
              <option key={id} value={id}>{t(`research.status.${id}`)}</option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>{t("research.runs.minRoundTrips")}</span>
          <input
            inputMode="numeric"
            value={draft.minRoundTrips ?? ""}
            onChange={(e) => setDraft({ ...draft, minRoundTrips: Number(e.target.value) || undefined })}
          />
        </label>
        <button type="submit" className="ghost">{t("research.runs.apply")}</button>
      </form>
      {runs.isError ? <ErrorNotice error={runs.error} /> : null}
      <div className="table-wrap">
        <table>
          <caption className="sr-only">{t("research.runs.table")}</caption>
          <thead>
            <tr>
              <th scope="col"><span className="sr-only">{t("research.runs.select")}</span></th>
              <th scope="col">{t("research.runs.run")}</th>
              <th scope="col">{t("research.runs.status")}</th>
              {METRIC_COLUMNS.map((column) => {
                const active = filters.sort === column.sort;
                return (
                  <th
                    key={column.key}
                    scope="col"
                    className="num"
                    aria-sort={active ? (filters.descending ? "descending" : "ascending") : column.sort ? "none" : undefined}
                  >
                    {column.sort ? (
                      <button type="button" className="sort" onClick={() => sortBy(column)}>
                        {t(`research.metrics.${column.key}`)}
                        <span className={`sort-mark ${active ? (filters.descending ? "descending" : "ascending") : ""}`} aria-hidden="true" />
                      </button>
                    ) : (
                      t(`research.metrics.${column.key}`)
                    )}
                  </th>
                );
              })}
              <th scope="col" className="num">{t("research.metrics.attempts")}</th>
              <th scope="col" className="num">{t("research.runs.warnings")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={METRIC_COLUMNS.length + 5} className="empty">
                  {runs.isPending ? t("research.loading") : t("research.runs.empty")}
                </td>
              </tr>
            ) : (
              rows.map((row) => (
                <tr key={row.run_id}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={t("research.runs.pick", { run: row.run_id })}
                      checked={chosen.includes(row.run_id)}
                      disabled={!chosen.includes(row.run_id) && chosen.length >= MAX_COMPARE}
                      onChange={() => toggle(row.run_id)}
                    />
                  </td>
                  <td>
                    <button type="button" className="link" onClick={() => navigate(`/runs/${row.run_id}`)}>
                      {runLabel(row.strategy, row.strategy_version, row.symbol, row.timeframe)}
                    </button>
                  </td>
                  <td>{t(`research.status.${row.status}`)}</td>
                  {METRIC_COLUMNS.map((column) => (
                    <td key={column.key} className="num">
                      {metricText(column.value(row), column.unit ?? PLAIN, locale, t("research.missing"))}
                    </td>
                  ))}
                  <td className="num">{row.attempts ?? t("research.missing")}</td>
                  <td className="num">{row.warnings}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      <Pager offset={filters.offset} limit={filters.limit} total={runs.data?.total ?? 0} onChange={(offset) => setFilters({ ...filters, offset })} />
      <p className="hint">{t("research.runs.compareHint", { min: MIN_COMPARE, max: MAX_COMPARE })}</p>
    </section>
  );
}
