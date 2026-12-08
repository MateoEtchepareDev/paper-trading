/* The running bots: grid and DCA live runs (labels bot.grid and bot.dca) with their bot numbers from
   the API, and rebalancing sessions (driver bot.rebalance) with their live rebalance numbers from
   the same endpoint. Each row links to its live page or session and can be stopped. */
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import { useAgents, useStopAgent, type AgentRow } from "../../api/agents";
import { useBotNumbers, useRebalanceNumbers } from "../../api/bots";
import { useLiveRuns, useStopLive, type LiveRun } from "../../api/research";
import { rebalanceLiveRows, rowsFor, type NumberRow } from "../../bots/numbers";
import { useLanguage } from "../../i18n/useLanguage";
import { ErrorNotice } from "../ErrorNotice";

function NumberList({ rows, label }: { rows: NumberRow[]; label: string }) {
  return (
    <dl className="bot-numbers" aria-label={label}>
      {rows.map((item) => (
        <div key={item.label}>
          <dt>{item.label}</dt>
          <dd>{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function LiveBotRow({ run }: { run: LiveRun }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const kind = run.label === "bot.dca" ? "dca" : "grid";
  const numbers = useBotNumbers(run.run_id, true);
  const stop = useStopLive();
  const runId = encodeURIComponent(run.run_id);
  return (
    <tr>
      <th scope="row">
        <Link to={`/live/${runId}`}>{t(`bots.kind.${kind}`)}</Link>
        <br />
        <small className="hint">{run.run_id}</small>
      </th>
      <td>{run.symbol}</td>
      <td>{t(`bots.status.${run.status}`, { defaultValue: run.status })}</td>
      <td>
        {numbers.isError ? <ErrorNotice error={numbers.error} /> : null}
        {numbers.data ? (
          <NumberList rows={rowsFor(kind, numbers.data.bot_numbers, t, locale)} label={String(t("bots.running.numbers"))} />
        ) : (
          <p className="hint">{t("bots.running.loading")}</p>
        )}
      </td>
      <td>
        <button
          type="button"
          className="ghost"
          disabled={run.status !== "running" || stop.isPending}
          onClick={() => stop.mutate({ id: run.run_id, close: false })}
        >
          {t("bots.running.stop")}
        </button>
      </td>
    </tr>
  );
}

function RebalanceRow({ agent }: { agent: AgentRow }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const stop = useStopAgent(agent.agent_id);
  const numbers = useRebalanceNumbers(agent.agent_id, true);
  const rows: NumberRow[] = numbers.data
    ? [
        ...rebalanceLiveRows(numbers.data.bot_numbers, t, locale),
        { label: String(t("bots.running.wakes")), value: String(agent.wakes) },
        { label: String(t("bots.running.decisions")), value: String(agent.decisions_today) },
      ]
    : [];
  return (
    <tr>
      <th scope="row">
        <Link to={`/agents/${encodeURIComponent(agent.agent_id)}`}>{t("bots.kind.rebalance")}</Link>
        <br />
        <small className="hint">{agent.agent_id}</small>
      </th>
      <td>{agent.symbols.join(", ")}</td>
      <td>{t(`agents.status.${agent.status}`, { defaultValue: agent.status })}</td>
      <td>
        {numbers.isError ? <ErrorNotice error={numbers.error} /> : null}
        {numbers.data ? (
          <NumberList rows={rows} label={String(t("bots.running.numbers"))} />
        ) : (
          <p className="hint">{t("bots.running.loading")}</p>
        )}
      </td>
      <td>
        <button
          type="button"
          className="ghost"
          disabled={agent.status === "stopped" || stop.isPending}
          onClick={() => stop.mutate(false)}
        >
          {t("bots.running.stop")}
        </button>
      </td>
    </tr>
  );
}

export function RunningBots() {
  const { t } = useTranslation();
  const live = useLiveRuns();
  const agents = useAgents();
  const bots = (live.data ?? []).filter((run) => run.label.startsWith("bot."));
  const sessions = (agents.data ?? []).filter((row) => row.driver === "bot.rebalance");
  const count = bots.length + sessions.length;
  return (
    <section className="bot-running" aria-labelledby="bots-running-title">
      <h2 id="bots-running-title" className="panel-title">
        {t("bots.running.title")}
      </h2>
      {live.isError ? <ErrorNotice error={live.error} /> : null}
      {agents.isError ? <ErrorNotice error={agents.error} /> : null}
      {count === 0 && !live.isPending && !agents.isPending ? <p className="hint">{t("bots.running.empty")}</p> : null}
      {count > 0 ? (
        <div className="table-scroll">
          <table className="data" aria-label={String(t("bots.running.table"))}>
            <thead>
              <tr>
                <th scope="col">{t("bots.running.bot")}</th>
                <th scope="col">{t("bots.running.pair")}</th>
                <th scope="col">{t("bots.running.status")}</th>
                <th scope="col">{t("bots.running.numbersCol")}</th>
                <th scope="col">{t("bots.running.actions")}</th>
              </tr>
            </thead>
            <tbody>
              {bots.map((run) => (
                <LiveBotRow key={run.run_id} run={run} />
              ))}
              {sessions.map((agent) => (
                <RebalanceRow key={agent.agent_id} agent={agent} />
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}
