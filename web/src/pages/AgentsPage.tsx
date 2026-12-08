/* Agent sessions: the list with filters, start a trade or supervisor session, and pause every
   running agent at once (admin, asks first, reports how many it paused). */
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { useAgents, usePauseAll } from "../api/agents";
import { useIsAdmin } from "../api/queries";
import { AgentStartForm } from "../components/agents/AgentStartForm";
import { ConfirmDialog } from "../components/ConfirmDialog";
import { ErrorNotice } from "../components/ErrorNotice";
import { formatDateTime } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";

const STATUSES = ["running", "paused", "stopped", "failed", "starting"] as const;
const KINDS = ["trade", "supervise"] as const;

export function AgentsPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const admin = useIsAdmin();
  const agents = useAgents();
  const pauseAll = usePauseAll();
  const [status, setStatus] = useState("all");
  const [kind, setKind] = useState("all");
  const [starting, setStarting] = useState(false);
  const [asking, setAsking] = useState(false);
  const [paused, setPaused] = useState<number | null>(null);

  const rows = (agents.data ?? []).filter(
    (row) => (status === "all" || row.status === status) && (kind === "all" || row.kind === kind),
  );

  function confirmPauseAll() {
    pauseAll.mutate(undefined, {
      onSuccess: (result) => {
        setPaused(result.paused);
        setAsking(false);
      },
    });
  }

  return (
    <section aria-labelledby="page-title">
      <div className="page-head">
        <h1 id="page-title">{t("agents.title")}</h1>
        <div className="toolbar">
          <button type="button" onClick={() => setStarting(!starting)} aria-expanded={starting}>
            {t("agents.list.start")}
          </button>
          <Link to="/agents/compare">{t("agents.list.compare")}</Link>
          <button type="button" className="ghost" disabled={!admin} onClick={() => setAsking(true)}>
            {t("agents.list.pauseAll")}
          </button>
        </div>
      </div>
      {!admin ? <p className="hint">{t("agents.list.pauseAllAdmin")}</p> : null}
      {paused !== null ? (
        <p role="status" className="notice-line">
          {t("agents.list.pausedCount", { count: paused })}
        </p>
      ) : null}
      {pauseAll.isError ? <ErrorNotice error={pauseAll.error} /> : null}
      {starting ? <AgentStartForm onCancel={() => setStarting(false)} /> : null}

      <div className="filters">
        <label className="field inline">
          <span>{t("agents.list.status")}</span>
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="all">{t("agents.list.all")}</option>
            {STATUSES.map((id) => (
              <option key={id} value={id}>
                {t(`agents.status.${id}`)}
              </option>
            ))}
          </select>
        </label>
        <label className="field inline">
          <span>{t("agents.list.kind")}</span>
          <select value={kind} onChange={(e) => setKind(e.target.value)}>
            <option value="all">{t("agents.list.all")}</option>
            {KINDS.map((id) => (
              <option key={id} value={id}>
                {t(`agents.kind.${id}`)}
              </option>
            ))}
          </select>
        </label>
      </div>

      {agents.isError ? <ErrorNotice error={agents.error} /> : null}
      {rows.length === 0 && !agents.isPending ? <p className="hint">{t("agents.list.empty")}</p> : null}
      {rows.length > 0 ? (
        <div className="table-scroll">
          <table className="data" aria-label={t("agents.list.table")}>
            <thead>
              <tr>
                <th scope="col">{t("agents.list.session")}</th>
                <th scope="col">{t("agents.list.kindCol")}</th>
                <th scope="col">{t("agents.list.model")}</th>
                <th scope="col">{t("agents.list.symbols")}</th>
                <th scope="col">{t("agents.list.statusCol")}</th>
                <th scope="col">{t("agents.list.budget")}</th>
                <th scope="col">{t("agents.list.equity")}</th>
                <th scope="col">{t("agents.list.pnl")}</th>
                <th scope="col">{t("agents.list.decisionsToday")}</th>
                <th scope="col">{t("agents.list.lastDecision")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.agent_id}>
                  <th scope="row">
                    <Link to={`/agents/${encodeURIComponent(row.agent_id)}`}>{row.agent_id}</Link>
                  </th>
                  <td>{t(`agents.kind.${row.kind}`, { defaultValue: row.kind })}</td>
                  <td>{row.builtin?.model ? String(row.builtin.model) : t(`agents.driver.${row.driver}`, { defaultValue: row.driver })}</td>
                  <td>{row.symbols.join(", ")}</td>
                  <td>
                    {t(`agents.status.${row.status}`, { defaultValue: row.status })}
                    {row.pause_reason ? <small className="hint"> {t(`agents.pauseReason.${row.pause_reason}`, { defaultValue: row.pause_reason })}</small> : null}
                  </td>
                  <td>{row.budget}</td>
                  <td>{row.equity ?? t("agents.missing")}</td>
                  <td>{row.pnl ?? t("agents.missing")}</td>
                  <td>{row.decisions_today}</td>
                  <td>{row.last_decision == null ? t("agents.missing") : formatDateTime(row.last_decision, locale)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
      {asking ? (
        <ConfirmDialog
          title={t("agents.list.pauseAllTitle")}
          confirmLabel={t("agents.list.pauseAllConfirm")}
          disabled={pauseAll.isPending}
          onCancel={() => setAsking(false)}
          onConfirm={confirmPauseAll}
        >
          <p>{t("agents.list.pauseAllExplain", { count: rows.filter((r) => r.status === "running").length })}</p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
