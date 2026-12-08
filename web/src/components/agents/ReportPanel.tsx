/* The F34 report of one session: forward metrics, hit rates, the calibration table, the baselines,
   significance, cost and the warnings in plain words. Numbers are shown as the API gives them. */
import { useTranslation } from "react-i18next";

import { useAgentReport, type RateBlock } from "../../api/agents";
import { formatNumber } from "../../format/format";
import { useLanguage } from "../../i18n/useLanguage";
import { ErrorNotice } from "../ErrorNotice";

const FORWARD = ["return_pct", "max_drawdown_pct", "sharpe", "sortino", "win_rate_pct", "profit_factor", "exposure_pct"] as const;

function rateText(rate: RateBlock, t: (key: string) => string): string {
  if (rate.count === 0) return t("agents.missing");
  return `${rate.hits}/${rate.count}${rate.pct === null ? "" : ` (${rate.pct}%)`}`;
}

function numberText(value: number | null | undefined, locale: string, t: (key: string) => string): string {
  return value === null || value === undefined ? t("agents.missing") : formatNumber(value, locale, 2);
}

export function ReportPanel({ agentId }: { agentId: string }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const report = useAgentReport(agentId);
  if (report.isError) return <ErrorNotice error={report.error} />;
  const data = report.data;
  if (data === undefined) return <p>{t("agents.loading")}</p>;
  const sig = data.significance;
  const strategy = data.baselines.strategy;
  return (
    <div className="report">
      <section className="card" aria-labelledby="forward-title">
        <h3 id="forward-title" className="panel-title">
          {t("agents.report.forward")}
        </h3>
        <dl className="facts">
          {FORWARD.map((key) => (
            <div key={key}>
              <dt>{t(`agents.report.metric.${key}`)}</dt>
              <dd>{numberText(data.forward[key], locale, t)}</dd>
            </div>
          ))}
          <dt>{t("agents.report.days")}</dt>
          <dd>{numberText(data.period.days, locale, t)}</dd>
        </dl>
      </section>
      <section className="card" aria-labelledby="hits-title">
        <h3 id="hits-title" className="panel-title">
          {t("agents.report.hits")}
        </h3>
        <dl className="facts">
          <dt>{t("agents.report.hit1h")}</dt>
          <dd>{rateText(data.decisions.hit_rate_1h, t)}</dd>
          <dt>{t("agents.report.hit4h")}</dt>
          <dd>{rateText(data.decisions.hit_rate_4h, t)}</dd>
          <dt>{t("agents.report.decisions")}</dt>
          <dd>{String(data.decisions.count)}</dd>
          <dt>{t("agents.report.pending")}</dt>
          <dd>{String(data.decisions.pending)}</dd>
        </dl>
        <table className="data">
          <caption>{t("agents.report.calibration")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("agents.report.bucket")}</th>
              <th scope="col">{t("agents.report.hitsOf")}</th>
            </tr>
          </thead>
          <tbody>
            {Object.entries(data.decisions.calibration).map(([bucket, rate]) => (
              <tr key={bucket}>
                <th scope="row">{bucket}</th>
                <td>{rateText(rate, t)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      <section className="card" aria-labelledby="base-title">
        <h3 id="base-title" className="panel-title">
          {t("agents.report.baselines")}
        </h3>
        <dl className="facts">
          <dt>{t("agents.report.buyAndHold")}</dt>
          <dd>
            {data.baselines.buy_and_hold === null
              ? t("agents.missing")
              : `${numberText(data.baselines.buy_and_hold.return_pct, locale, t)}%`}
          </dd>
          <dt>{t("agents.report.strategy")}</dt>
          <dd>
            {strategy === null
              ? t("agents.missing")
              : `${String(strategy.ref ?? "")}: ${String(strategy.status ?? "")}${
                  typeof strategy.vs_session_pct === "number" ? ` (${numberText(strategy.vs_session_pct, locale, t)}%)` : ""
                }`}
          </dd>
        </dl>
      </section>
      <section className="card" aria-labelledby="sig-title">
        <h3 id="sig-title" className="panel-title">
          {t("agents.report.significance")}
        </h3>
        <dl className="facts">
          <dt>{t("agents.report.signHits")}</dt>
          <dd>
            {sig.hits}/{sig.trials}
          </dd>
          <dt>{t("agents.report.signP")}</dt>
          <dd>{numberText(sig.sign_test_p, locale, t)}</dd>
          <dt>{t("agents.report.excess")}</dt>
          <dd>{numberText(sig.excess_pct, locale, t)}</dd>
          <dt>{t("agents.report.noise")}</dt>
          <dd>{numberText(sig.noise_pct, locale, t)}</dd>
          <dt>{t("agents.report.insideNoise")}</dt>
          <dd>{sig.inside_noise === null ? t("agents.missing") : sig.inside_noise ? t("agents.yes") : t("agents.no")}</dd>
        </dl>
      </section>
      <section className="card" aria-labelledby="cost-report-title">
        <h3 id="cost-report-title" className="panel-title">
          {t("agents.report.cost")}
        </h3>
        <dl className="facts">
          <dt>{t("agents.report.calls")}</dt>
          <dd>{String(data.cost.model_calls)}</dd>
          <dt>{t("agents.report.tokens")}</dt>
          <dd>
            {data.cost.tokens_in} / {data.cost.tokens_out}
          </dd>
          <dt>{t("agents.report.refusals")}</dt>
          <dd>
            {Object.keys(data.cost.refusals_by_limit).length === 0
              ? t("agents.report.none")
              : Object.entries(data.cost.refusals_by_limit)
                  .map(([limit, count]) => `${limit}: ${count}`)
                  .join(", ")}
          </dd>
        </dl>
      </section>
      <section aria-labelledby="warn-title">
        <h3 id="warn-title" className="panel-title">
          {t("agents.report.warnings")}
        </h3>
        {data.warnings.length === 0 ? (
          <p className="hint">{t("agents.report.noWarnings")}</p>
        ) : (
          <ul className="log-lines">
            {data.warnings.map((warning, index) => (
              <li key={index}>{warning}</li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
