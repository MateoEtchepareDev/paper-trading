/* Parameter sweeps (F22). /sweeps/new is the grid form for one saved strategy version (opened from
   the strategy page or a run: "Sweep parameters"). /sweeps/:id shows the sweep while it runs and
   when it is done: progress with Cancel, the heatmap for two parameters, and the ranked table. */
import { useState } from "react";
import type { TFunction } from "i18next";
import { Link, useParams, useSearchParams } from "react-router";
import { useTranslation } from "react-i18next";

import { useStrategyVersion } from "../api/research";
import { useCancelSweep, useSweep, type SweepFilters, type SweepView } from "../api/sweeps";
import { ErrorNotice } from "../components/ErrorNotice";
import { SweepForm, type SweepPrefill } from "../components/sweep/SweepForm";
import { SweepHeatmap } from "../components/sweep/SweepHeatmap";
import { SweepTable } from "../components/sweep/SweepTable";
import { useLanguage } from "../i18n/useLanguage";
import { metricText, type Unit } from "../research/format";
import { errorTitle } from "../research/notices";
import { SWEEP_METRICS, metricUnit } from "../sweeps/metrics";

const COUNT: Unit = "count";
const RATIO: Unit = "ratio";

const DEFAULT_PREFILL = {
  symbol: "BTCUSDT",
  timeframe: "1h",
  start: "2026-01-01",
  end: "2026-02-01",
  initialQuote: "10000",
};

function splitStrategy(text: string): { name: string; version: number } | null {
  const at = text.lastIndexOf("@");
  if (at <= 0) return null;
  const version = Number(text.slice(at + 1));
  return Number.isInteger(version) && version > 0 ? { name: text.slice(0, at), version } : null;
}

function paramsOf(text: string | null): Record<string, unknown> {
  if (!text) return {};
  try {
    const value: unknown = JSON.parse(text);
    return typeof value === "object" && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

export function SweepNewPage() {
  const { t } = useTranslation();
  const [search] = useSearchParams();
  const target = splitStrategy(search.get("strategy") ?? "");
  const version = useStrategyVersion(target?.name ?? "", target?.version ?? 0);
  const run = search.get("run");

  if (!target) {
    return (
      <section aria-labelledby="page-title">
        <h1 id="page-title">{String(t("sweeps.newTitle"))}</h1>
        <p>
          <Link to="/strategies">{String(t("sweeps.chooseStrategy"))}</Link>
        </p>
      </section>
    );
  }
  const prefill: SweepPrefill = {
    symbol: search.get("symbol") ?? DEFAULT_PREFILL.symbol,
    timeframe: search.get("timeframe") ?? DEFAULT_PREFILL.timeframe,
    start: search.get("start") ?? DEFAULT_PREFILL.start,
    end: search.get("end") ?? DEFAULT_PREFILL.end,
    initialQuote: DEFAULT_PREFILL.initialQuote,
    params: paramsOf(search.get("params")),
  };
  const back = `/strategies/${encodeURIComponent(target.name)}/${target.version}`;

  return (
    <section aria-labelledby="page-title">
      <p>
        <Link to={back}>{String(t("sweeps.backToStrategy"))}</Link>
      </p>
      <h1 id="page-title" className="sr-only">
        {String(t("sweeps.newTitle"))}
      </h1>
      {version.isError ? <ErrorNotice error={version.error} /> : null}
      {version.data ? (
        <SweepForm
          strategy={target.name}
          version={target.version}
          declared={version.data.params}
          prefill={prefill}
          runLink={run ? `/runs/${encodeURIComponent(run)}` : null}
        />
      ) : null}
    </section>
  );
}

export function SweepPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const { id = "" } = useParams();
  const [filters, setFilters] = useState<SweepFilters>({ x: null, y: null, metric: "total_return" });
  const view = useSweep(id, filters);
  const cancel = useCancelSweep(id);
  const data = view.data;

  if (view.isError) {
    return (
      <section aria-labelledby="page-title">
        <h1 id="page-title">{String(t("sweeps.title"))}</h1>
        <ErrorNotice error={view.error} />
      </section>
    );
  }
  if (!data) {
    return <p>{String(t("research.loading"))}</p>;
  }

  const axes = Object.keys(data.axes);
  const metricLabel = String(t(`sweeps.metric.${data.metric}`));
  const unit = metricUnit(data.metric);
  const progress = data.progress;
  const finished = progress.done + progress.failed + progress.cancelled;
  const newSweep = data.strategy
    ? `/sweeps/new?strategy=${encodeURIComponent(`${data.strategy}@${data.strategy_version ?? 1}`)}&symbol=${data.symbol}&timeframe=${data.timeframe}`
    : "/sweeps";

  return (
    <section aria-labelledby="page-title">
      <p>
        <Link to="/sweeps">{String(t("sweeps.back"))}</Link>
      </p>
      <h1 id="page-title">
        {String(t("sweeps.title"))} <span className="hint">{data.sweep_id}</span>
      </h1>
      <dl className="facts">
        <dt>{String(t("sweeps.facts.status"))}</dt>
        <dd>{String(t(`sweeps.status.${data.status}`))}</dd>
        <dt>{String(t("sweeps.facts.strategy"))}</dt>
        <dd>{data.strategy ? `${data.strategy}@${data.strategy_version ?? 1}` : String(t("research.missing"))}</dd>
        <dt>{String(t("sweeps.facts.market"))}</dt>
        <dd>
          {data.symbol} · {data.timeframe}
        </dd>
        <dt>{String(t("sweeps.facts.attempts"))}</dt>
        <dd>{metricText(data.attempts, COUNT, locale, "")}</dd>
      </dl>

      <section className="card" aria-labelledby="sweep-progress-title">
        <h2 id="sweep-progress-title" className="panel-title">
          {String(t("sweeps.progress.title"))}
        </h2>
        <progress value={finished} max={Math.max(progress.total, 1)} aria-label={String(t("sweeps.progress.label"))}>
          {finished}
        </progress>
        <p>
          {String(
            t("sweeps.progress.counts", {
              done: progress.done,
              running: progress.running,
              queued: progress.queued,
              failed: progress.failed,
              cancelled: progress.cancelled,
              total: progress.total,
            }),
          )}
        </p>
        {data.status === "running" ? (
          <button type="button" className="submit sell" disabled={cancel.isPending} onClick={() => cancel.mutate()}>
            {String(t("sweeps.progress.cancel"))}
          </button>
        ) : null}
        {cancel.isError ? <ErrorNotice error={cancel.error} /> : null}
        {data.status === "cancelled" ? <p className="hint">{String(t("sweeps.progress.cancelledNote"))}</p> : null}
        {data.error ? <p className="notice" role="alert">{String(errorTitle(data.error.code, t))}</p> : null}
      </section>

      <section className="card" aria-labelledby="sweep-best-title">
        <h2 id="sweep-best-title" className="panel-title">
          {String(t("sweeps.best.title"))}
        </h2>
        {data.best ? (
          <p>
            {metricLabel}: {metricText(data.best.score, unit, locale, String(t("research.missing")))} ·{" "}
            <Link to={`/runs/${encodeURIComponent(data.best.run_id)}`}>{data.best.run_id}</Link>
          </p>
        ) : (
          <p className="hint">{String(t("sweeps.best.none"))}</p>
        )}
        {data.deflated_sharpe !== null ? (
          <p className="hint">
            {String(t("sweeps.best.deflated", { value: metricText(data.deflated_sharpe, RATIO, locale, ""), attempts: data.attempts }))}
          </p>
        ) : null}
      </section>

      <div className="toolbar">
        <label>
          {String(t("sweeps.metricLabel"))}{" "}
          <select value={data.metric} onChange={(event) => setFilters((f) => ({ ...f, metric: event.target.value }))}>
            {SWEEP_METRICS.map((metric) => (
              <option key={metric} value={metric}>
                {String(t(`sweeps.metric.${metric}`))}
              </option>
            ))}
          </select>
        </label>
        <Link to={newSweep}>{String(t("sweeps.newSweep"))}</Link>
      </div>

      {axes.length >= 2 && data.heatmap.y ? (
        <>
          <div className="toolbar">
            <AxisPicker
              label={String(t("sweeps.axisX"))}
              axes={axes.filter((name) => name !== data.heatmap.y?.name)}
              value={data.heatmap.x.name}
              onChange={(x) => setFilters((f) => ({ ...f, x }))}
            />
            <AxisPicker
              label={String(t("sweeps.axisY"))}
              axes={axes.filter((name) => name !== data.heatmap.x.name)}
              value={data.heatmap.y.name}
              onChange={(y) => setFilters((f) => ({ ...f, y }))}
            />
          </div>
          <SweepHeatmap
            heatmap={data.heatmap}
            rows={data.table}
            unit={unit}
            locale={locale}
            metricLabel={metricLabel}
            warning={warningText(data, t)}
          />
        </>
      ) : (
        <p className="hint">{String(t("sweeps.heatmap.needTwo"))}</p>
      )}

      <section aria-labelledby="sweep-table-title">
        <h2 id="sweep-table-title" className="panel-title">
          {String(t("sweeps.table.title"))}
        </h2>
        {warningText(data, t) && axes.length < 2 ? <p className="notice">{warningText(data, t)}</p> : null}
        <SweepTable
          rows={data.table}
          paramNames={axes}
          metricLabel={metricLabel}
          unit={unit}
          locale={locale}
          caption={String(t("sweeps.table.caption", { metric: metricLabel }))}
        />
      </section>
    </section>
  );
}

function warningText(view: SweepView, t: TFunction): string | null {
  const peak = view.warnings.find((warning) => warning.code === "isolated_peak");
  if (peak) return String(t("sweeps.warn.isolated_peak"));
  if (view.warnings.length > 0) return String(t("sweeps.warn.other"));
  return null;
}

function AxisPicker({ label, axes, value, onChange }: { label: string; axes: string[]; value: string; onChange: (name: string) => void }) {
  return (
    <label>
      {label}{" "}
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        {axes.map((name) => (
          <option key={name} value={name}>
            {name}
          </option>
        ))}
      </select>
    </label>
  );
}
