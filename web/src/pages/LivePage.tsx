/* Live runs: status, P&L (realised and unrealised), return, APR, drawdown and runtime, with Stop and
   Stop-and-close (a confirmation names the run). The start form shows the run limit and the free
   balance. Numbers are the API's strings, as GET /api/live returns them. */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router";

import { useLiveRuns, useStopLive, type LiveRun } from "../api/research";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ErrorNotice } from "../components/ErrorNotice";
import { LiveStartForm } from "../components/LiveStartForm";
import { metricText, runtimeMinutes } from "../research/format";
import { useLanguage } from "../i18n/useLanguage";

const PCT = "pct" as const;

export function LivePage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const navigate = useNavigate();
  const runs = useLiveRuns();
  const stop = useStopLive();
  const [pending, setPending] = useState<{ run: LiveRun; close: boolean } | null>(null);
  const rows = runs.data ?? [];
  const active = rows.filter((row) => row.status === "running").length;
  const [now] = useState(() => Date.now());

  function confirm() {
    if (pending === null) return;
    stop.mutate({ id: pending.run.run_id, close: pending.close }, { onSettled: () => setPending(null) });
  }

  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{t("nav.live")}</h1>
      {runs.isError ? <ErrorNotice error={runs.error} /> : null}
      {stop.isError ? <ErrorNotice error={stop.error} /> : null}
      <div className="research-grid">
        <div className="table-wrap">
          <table>
            <caption className="sr-only">{t("research.live.table")}</caption>
            <thead>
              <tr>
                <th scope="col">{t("research.live.run")}</th>
                <th scope="col">{t("research.live.status")}</th>
                <th scope="col" className="num">{t("research.live.realized")}</th>
                <th scope="col" className="num">{t("research.live.unrealized")}</th>
                <th scope="col" className="num">{t("research.live.return")}</th>
                <th scope="col" className="num">{t("research.live.apr")}</th>
                <th scope="col" className="num">{t("research.live.drawdown")}</th>
                <th scope="col" className="num">{t("research.live.runtime")}</th>
                <th scope="col">{t("research.live.stops")}</th>
                <th scope="col"><span className="sr-only">{t("research.live.actions")}</span></th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={10} className="empty">{t("research.live.empty")}</td>
                </tr>
              ) : (
                rows.map((run) => (
                  <tr key={run.run_id}>
                    <td>
                      <button type="button" className="link" onClick={() => navigate(`/live/${run.run_id}`)}>
                        {run.label}
                      </button>
                    </td>
                    <td>{t(`research.live.statuses.${run.status}`, { defaultValue: run.status })}</td>
                    <td className="num">{run.realized}</td>
                    <td className="num">{run.unrealized}</td>
                    <td className="num">{run.return_pct}%</td>
                    <td className="num">{run.apr_pct === null ? t("research.missing") : `${run.apr_pct}%`}</td>
                    <td className="num">{metricText(run.max_drawdown_pct, PCT, locale, t("research.missing"))}</td>
                    <td className="num">{t("research.live.minutes", { count: runtimeMinutes(run, now) })}</td>
                    <td>{run.stops.length === 0 ? t("research.missing") : run.stops.join("; ")}</td>
                    <td>
                      {run.status === "running" ? (
                        <div className="toolbar">
                          <button type="button" className="ghost" onClick={() => setPending({ run, close: false })}>
                            {t("research.live.stop")}
                          </button>
                          <button type="button" className="ghost" onClick={() => setPending({ run, close: true })}>
                            {t("research.live.stopClose")}
                          </button>
                        </div>
                      ) : null}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
        <LiveStartForm activeRuns={active} onStarted={(run) => navigate(`/live/${run.run_id}`)} />
      </div>
      {pending ? (
        <ConfirmDialog
          title={pending.close ? t("research.live.confirmCloseTitle", { run: pending.run.label }) : t("research.live.confirmStopTitle", { run: pending.run.label })}
          confirmLabel={pending.close ? t("research.live.stopClose") : t("research.live.stop")}
          disabled={stop.isPending}
          onConfirm={confirm}
          onCancel={() => setPending(null)}
        >
          <p>{pending.close ? t("research.live.confirmClose") : t("research.live.confirmStop")}</p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
