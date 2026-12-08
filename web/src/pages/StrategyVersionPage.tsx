/* One saved version: its code (read-only), notes, parameters with defaults and its runs. Validate
   is a dry run that saves nothing; New backtest opens the form prefilled with this version. */
import { useState } from "react";
import { Link, useParams } from "react-router";
import { useTranslation } from "react-i18next";

import { useRuns, useStrategyVersion, useStrategyVersions, useValidateStrategy } from "../api/research";
import { describeError } from "../api/errors";
import { CodeView } from "../components/CodeView";
import { ErrorNotice } from "../components/ErrorNotice";
import { RUN_PAGE } from "../research/options";
import { useLanguage } from "../i18n/useLanguage";
import { formatDateTime } from "../format/format";

export function StrategyVersionPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const params = useParams();
  const name = params.name ?? "";
  const version = Number(params.version ?? "0");
  const detail = useStrategyVersion(name, version);
  const versions = useStrategyVersions(name);
  const runs = useRuns({ strategy: name, sort: "created", descending: true, limit: RUN_PAGE, offset: 0 });
  const validate = useValidateStrategy();
  const [symbol] = useState("BTCUSDT");
  const [timeframe] = useState("1h");

  const data = detail.data;
  const result = validate.data;
  const failure = validate.error ? describeError(validate.error, t) : null;

  return (
    <section aria-labelledby="page-title">
      <p>
        <Link to="/strategies">{t("research.strategies.back")}</Link>
      </p>
      <h1 id="page-title">
        {name} <span className="hint">{t("research.strategies.version", { version })}</span>
      </h1>
      {detail.isError ? <ErrorNotice error={detail.error} /> : null}
      {data ? (
        <>
          <dl className="facts">
            <dt>{t("research.strategies.savedAt")}</dt>
            <dd>{formatDateTime(data.saved_at, locale)}</dd>
            <dt>{t("research.strategies.warmup")}</dt>
            <dd>{data.warmup}</dd>
            <dt>{t("research.strategies.note")}</dt>
            <dd>{data.note ?? t("research.missing")}</dd>
          </dl>
          <CodeView code={data.code} label={t("research.strategies.code")} />
          <h2>{t("research.strategies.params")}</h2>
          {Object.keys(data.params).length === 0 ? (
            <p className="hint">{t("research.strategies.noParams")}</p>
          ) : (
            <table>
              <thead>
                <tr>
                  <th scope="col">{t("research.strategies.paramName")}</th>
                  <th scope="col">{t("research.strategies.paramDefault")}</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(data.params).map(([key, value]) => (
                  <tr key={key}>
                    <th scope="row">{key}</th>
                    <td className="num">{JSON.stringify(value)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <div className="toolbar">
            <button
              type="button"
              className="submit buy"
              disabled={validate.isPending}
              onClick={() =>
                validate.mutate({ code: data.code, symbol, timeframe, params: data.params })
              }
            >
              {t("research.strategies.validate")}
            </button>
            <Link
              className="submit sell"
              to={`/runs?new=1&strategy=${encodeURIComponent(`${name}@${version}`)}&symbol=${symbol}&timeframe=${timeframe}&params=${encodeURIComponent(JSON.stringify(data.params))}`}
            >
              {t("research.strategies.newBacktest")}
            </Link>
            <Link
              className="submit sell"
              to={`/sweeps/new?strategy=${encodeURIComponent(`${name}@${version}`)}&symbol=${symbol}&timeframe=${timeframe}&params=${encodeURIComponent(JSON.stringify(data.params))}`}
            >
              {t("sweeps.open")}
            </Link>
          </div>
          {result ? (
            <section className="card" aria-live="polite">
              <h2 className="panel-title">{result.ok ? t("research.strategies.passed") : t("research.strategies.failed")}</h2>
              <p>{t("research.strategies.bars", { bars: result.bars, warmup: result.warmup })}</p>
              {result.rejected.length > 0 ? (
                <ul>
                  {result.rejected.map((row, index) => (
                    <li key={index}>
                      {row.message}
                      {row.hint ? <span className="hint"> {row.hint}</span> : null}
                    </li>
                  ))}
                </ul>
              ) : null}
            </section>
          ) : null}
          {failure ? (
            <div className="notice" role="alert">
              <p>{failure.message}</p>
              {failure.hint ? <p className="hint">{t("errorDetails.hint")}: {failure.hint}</p> : null}
            </div>
          ) : null}
        </>
      ) : null}
      <h2>{t("research.strategies.versionList")}</h2>
      <ul>
        {(versions.data ?? []).map((row) => (
          <li key={row.version}>
            <Link to={`/strategies/${encodeURIComponent(name)}/${row.version}`}>{t("research.strategies.version", { version: row.version })}</Link>
            {row.note ? <span className="hint"> {row.note}</span> : null}
          </li>
        ))}
      </ul>
      <h2>{t("research.strategies.runs")}</h2>
      <p className="hint">{t("research.strategies.runCount", { count: runs.data?.total ?? 0 })}</p>
      <Link to={`/runs?strategy=${encodeURIComponent(name)}`}>{t("research.strategies.seeRuns")}</Link>
    </section>
  );
}
