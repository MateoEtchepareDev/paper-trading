/* One backtest: its request and status, the metrics, the overfitting guard, the equity curve, the
   candle chart with trade markers, the tables, and the holdout check (enabled only when the holdout
   is on and the run is done). Every number is the API's value, formatted for the language. */
import { useMemo, useState } from "react";
import { Link, useParams } from "react-router";
import { useTranslation } from "react-i18next";

import {
  useHoldoutCheck,
  useReport,
  useRun,
  useRunEquity,
  useRunPart,
  type Holdout,
  type RoundTrip,
} from "../api/research";
import { useSettings } from "../api/queries";
import { describeError } from "../api/errors";
import { EquityChart } from "../components/EquityChart";
import { ErrorNotice } from "../components/ErrorNotice";
import { GuardPanel } from "../components/GuardPanel";
import { MagnifierPanel } from "../components/MagnifierPanel";
import { MetricsTable } from "../components/MetricsTable";
import { MonthlyReturns } from "../components/MonthlyReturns";
import { NoticeList } from "../components/NoticeList";
import { RunErrorNotice } from "../components/RunErrorNotice";
import { RunTables } from "../components/RunTables";
import { StoredCandleChart, type ChartMarker } from "../components/StoredCandleChart";
import { formatDateTime } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";
import { metricText, runLabel, type Unit } from "../research/format";

const RATIO: Unit = "ratio";
const PCT: Unit = "pct";

const HOLDOUT_ROWS = ["total_return_pct", "sharpe", "max_drawdown_pct"] as const;

function unitFor(key: (typeof HOLDOUT_ROWS)[number]): Unit {
  return key === "sharpe" ? RATIO : PCT;
}

function isoDay(ms: number): string {
  return new Date(ms).toISOString().slice(0, 10);
}

export function RunDetailPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const { id = "" } = useParams();
  const run = useRun(id);
  const settings = useSettings();
  const equity = useRunEquity(id);
  const trades = useRunPart<RoundTrip>(id, "trades", 0, 500);
  const holdout = useHoldoutCheck();
  const [focus, setFocus] = useState<number | null>(null);

  const data = run.data;
  const report = useReport(id, data?.status);
  const holdoutOn = (settings.data?.holdout_pct ?? 0) > 0;
  const canCheck = holdoutOn && data?.status === "done" && !holdout.isPending;

  const markers = useMemo<ChartMarker[]>(
    () =>
      (trades.data?.items ?? []).flatMap((trade) => [
        {
          time: trade.entry_time,
          kind: "entry" as const,
          label: t("research.chart.entry"),
          price: trade.entry_price,
        },
        {
          time: trade.exit_time,
          kind: "exit" as const,
          label: t("research.chart.exit"),
          price: trade.exit_price,
        },
      ]),
    [trades.data, t],
  );

  const curve = useMemo(
    () => (equity.data?.points ?? []).map((p) => ({ time: p.time, value: Number(p.equity) })),
    [equity.data],
  );
  const benchmark = useMemo(
    () => (equity.data?.benchmark ?? []).map((p) => ({ time: p.time, value: Number(p.equity) })),
    [equity.data],
  );

  if (run.isError) {
    return (
      <section aria-labelledby="page-title">
        <h1 id="page-title">{t("research.runDetail.title")}</h1>
        <ErrorNotice error={run.error} />
      </section>
    );
  }
  if (!data) {
    return <p>{t("research.loading")}</p>;
  }

  const req = data.request;
  const repeat = `/runs?new=1&strategy=${encodeURIComponent(
    req.strategy ? `${req.strategy}@${req.strategy_version ?? 1}` : "",
  )}&symbol=${req.symbol}&timeframe=${req.timeframe}&start=${isoDay(req.start)}&end=${isoDay(req.end)}&params=${encodeURIComponent(JSON.stringify(req.params))}`;
  const label = runLabel(req.strategy, req.strategy_version, req.symbol, req.timeframe);
  const check: Holdout | undefined = holdout.data;
  const failure = holdout.error ? describeError(holdout.error, t) : null;

  return (
    <section aria-labelledby="page-title">
      <p>
        <Link to="/runs">{t("research.runDetail.back")}</Link>
      </p>
      <h1 id="page-title">{label}</h1>
      <dl className="facts">
        <dt>{t("research.runDetail.status")}</dt>
        <dd>{t(`research.status.${data.status}`)}</dd>
        <dt>{t("research.runDetail.period")}</dt>
        <dd>
          {formatDateTime(req.start, locale)} – {formatDateTime(req.end, locale)}
        </dd>
        <dt>{t("research.runDetail.bars")}</dt>
        <dd>{data.bars}</dd>
        <dt>{t("research.runDetail.fingerprint")}</dt>
        <dd>
          <code>{data.fingerprint ?? t("research.missing")}</code>
        </dd>
      </dl>
      <p>
        <Link to={repeat}>{t("research.runDetail.repeat")}</Link>
      </p>
      {req.strategy ? (
        <p>
          <Link
            to={`/sweeps/new?run=${encodeURIComponent(id)}&strategy=${encodeURIComponent(`${req.strategy}@${req.strategy_version ?? 1}`)}&symbol=${req.symbol}&timeframe=${req.timeframe}&start=${isoDay(req.start)}&end=${isoDay(req.end)}&params=${encodeURIComponent(JSON.stringify(req.params))}`}
          >
            {t("sweeps.open")}
          </Link>
        </p>
      ) : null}
      {data.error ? <RunErrorNotice error={data.error} /> : null}

      <div className="research-grid">
        <div>
          {report.data?.metrics ? (
            <MetricsTable metrics={report.data.metrics} />
          ) : (
            <p className="hint">{t("research.runDetail.noMetrics")}</p>
          )}
        </div>
        <GuardPanel
          guard={report.data?.guard ?? null}
          notices={report.data?.notices ?? []}
          holdout={holdoutOn ? t("research.guard.holdoutOn", { pct: settings.data?.holdout_pct ?? 0 }) : t("research.guard.holdoutOff")}
        />
      </div>
      {report.data?.metrics ? (
        <MagnifierPanel metrics={report.data.metrics} enabled={req.bar_magnifier} />
      ) : null}
      {report.data?.metrics ? (
        <section className="card">
          <MonthlyReturns months={report.data.metrics.monthly_returns} years={report.data.metrics.yearly_returns} />
        </section>
      ) : null}

      <section className="card" aria-labelledby="holdout-title">
        <h2 id="holdout-title" className="panel-title">{t("research.holdout.title")}</h2>
        <p className="hint">{holdoutOn ? t("research.holdout.hint") : t("research.holdout.off")}</p>
        <button type="button" className="submit buy" disabled={!canCheck} onClick={() => holdout.mutate(id)}>
          {holdout.isPending ? t("research.holdout.running") : t("research.holdout.run")}
        </button>
        {failure ? (
          <div className="notice" role="alert">
            <p>{failure.message}</p>
            {failure.hint ? <p className="hint">{t("errorDetails.hint")}: {failure.hint}</p> : null}
          </div>
        ) : null}
        {check ? (
          <table>
            <caption className="sr-only">{t("research.holdout.table")}</caption>
            <thead>
              <tr>
                <th scope="col">{t("research.holdout.metric")}</th>
                <th scope="col" className="num">{t("research.holdout.inSample")}</th>
                <th scope="col" className="num">{t("research.holdout.holdout")}</th>
              </tr>
            </thead>
            <tbody>
              {HOLDOUT_ROWS.map((key) => (
                <tr key={key}>
                  <th scope="row">{t(`research.metrics.${key}`)}</th>
                  <td className="num">{metricText(check.in_sample?.[key], unitFor(key), locale, t("research.missing"))}</td>
                  <td className="num">{metricText(check.holdout?.[key], unitFor(key), locale, t("research.missing"))}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : null}
        {check ? <NoticeList notices={check.notices} label={t("research.guard.warnings")} /> : null}
      </section>

      <div className="research-grid">
        {curve.length > 0 ? (
          <EquityChart points={curve} benchmark={benchmark} label={t("research.equity.label", { run: label })} />
        ) : null}
        <StoredCandleChart
          symbol={req.symbol}
          timeframe={req.timeframe}
          start={req.start}
          end={req.end}
          markers={markers}
          focus={focus}
          label={t("research.chart.label", { run: label })}
        />
      </div>
      {focus !== null ? <p className="hint">{t("research.chart.focused", { time: formatDateTime(focus, locale) })}</p> : null}

      <RunTables runId={id} onFocusTrade={setFocus} />
    </section>
  );
}
