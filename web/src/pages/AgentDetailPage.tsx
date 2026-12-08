/* One agent session: status and controls, the numbers, the chart with a marker per decision and the
   fills, the journal beside it, the limits headroom, the cost, and the report and children tabs.
   Live updates come from the agent_* events on the feed; nothing here polls. */
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useParams } from "react-router";

import {
  useAgent,
  useAgentChildren,
  useAgentFills,
  useAgentOrders,
  useJournal,
  type AgentDecision,
} from "../api/agents";
import type { Fill } from "../api/types";
import { CandleChart, type DecisionMark, type OpenOrder, type Timeframe } from "../components/CandleChart";
import { ChildrenPanel } from "../components/agents/ChildrenPanel";
import { CostPanel } from "../components/agents/CostPanel";
import { Headroom } from "../components/agents/Headroom";
import { ReportPanel } from "../components/agents/ReportPanel";
import { SessionControls } from "../components/agents/SessionControls";
import { Timeline } from "../components/agents/Timeline";
import { ErrorNotice } from "../components/ErrorNotice";
import { Tabs } from "../components/Tabs";
import { actionKey } from "../agents/markers";
import { useIsAdmin } from "../api/queries";
import { formatDateTime } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";
import { multiply } from "../money/decimal";
import { TIMEFRAME_OPTIONS } from "../research/options";

type Panel = "report" | "children";

function averageLatency(decisions: readonly AgentDecision[]): number | null {
  const timed = decisions.filter((d) => d.latency_ms !== null && d.latency_ms !== undefined);
  if (timed.length === 0) return null;
  return Math.round(timed.reduce((sum, d) => sum + (d.latency_ms ?? 0), 0) / timed.length);
}

export function AgentDetailPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const admin = useIsAdmin();
  const { id = "" } = useParams();
  const agent = useAgent(id);
  const journal = useJournal(id);
  const openOrders = useAgentOrders(id, "open");
  const fills = useAgentFills(id);
  const childRuns = useAgentChildren(id, agent.data?.kind === "supervise");
  const [selected, setSelected] = useState<number | null>(null);
  const [panel, setPanel] = useState<Panel>("report");

  const data = agent.data;
  const decisions = useMemo(() => journal.data ?? [], [journal.data]);
  const marks = useMemo<DecisionMark[]>(
    () =>
      decisions.map((d) => ({
        id: d.decision_id,
        time: d.time,
        action: d.action,
        label: t(actionKey(d.action)),
      })),
    [decisions, t],
  );
  const chartFills = useMemo<Fill[]>(
    () =>
      data === undefined
        ? []
        : (fills.data ?? []).map((fill) => ({
            ...fill,
            symbol: data.symbols[0] ?? "",
            is_maker: false,
            quote_qty: multiply(fill.price, fill.qty),
          })),
    [fills.data, data],
  );
  const chartOrders = useMemo<OpenOrder[]>(() => openOrders.data ?? [], [openOrders.data]);
  const timeframe = (TIMEFRAME_OPTIONS as readonly string[]).includes(data?.timeframe ?? "")
    ? (data?.timeframe as Timeframe)
    : "1h";

  if (agent.isError) {
    return (
      <section aria-labelledby="page-title">
        <h1 id="page-title">{t("agents.detail.title")}</h1>
        <ErrorNotice error={agent.error} />
      </section>
    );
  }
  if (data === undefined) {
    return <p>{t("agents.loading")}</p>;
  }

  const symbol = data.symbols[0] ?? "";
  const openCount = (openOrders.data ?? []).length;
  const childCount = (childRuns.data ?? []).filter((run) => run.status === "running").length;
  const tabs = [
    { id: "report" as const, label: t("agents.detail.reportTab") },
    ...(data.kind === "supervise" ? [{ id: "children" as const, label: t("agents.detail.childrenTab") }] : []),
  ];

  return (
    <section aria-labelledby="page-title" className="agent-detail">
      <p>
        <Link to="/agents">{t("agents.detail.back")}</Link>
      </p>
      <h1 id="page-title">{t("agents.detail.heading", { id: data.agent_id })}</h1>
      <dl className="facts">
        <dt>{t("agents.detail.status")}</dt>
        <dd>
          <span data-testid="agent-status">{t(`agents.status.${data.status}`, { defaultValue: data.status })}</span>
          {data.pause_reason ? <> ({t(`agents.pauseReason.${data.pause_reason}`, { defaultValue: data.pause_reason })})</> : null}
        </dd>
        <dt>{t("agents.detail.kind")}</dt>
        <dd>{t(`agents.kind.${data.kind}`, { defaultValue: data.kind })}</dd>
        <dt>{t("agents.detail.symbols")}</dt>
        <dd>{data.symbols.join(", ")}</dd>
        <dt>{t("agents.detail.budget")}</dt>
        <dd>
          {data.budget} {data.quote_asset}
        </dd>
        <dt>{t("agents.detail.equity")}</dt>
        <dd>{data.equity ?? t("agents.missing")}</dd>
        <dt>{t("agents.detail.pnl")}</dt>
        <dd>{data.pnl ?? t("agents.missing")}</dd>
        <dt>{t("agents.detail.model")}</dt>
        <dd>{data.builtin?.model ? String(data.builtin.model) : t(`agents.driver.${data.driver}`, { defaultValue: data.driver })}</dd>
        <dt>{t("agents.detail.started")}</dt>
        <dd>{formatDateTime(data.created, locale)}</dd>
        {data.stop_reason ? (
          <>
            <dt>{t("agents.detail.stopReason")}</dt>
            <dd>{data.stop_reason}</dd>
          </>
        ) : null}
      </dl>
      <SessionControls agent={data} />
      {journal.isError ? <ErrorNotice error={journal.error} /> : null}
      <div className="research-grid agent-grid">
        <CandleChart
          symbol={symbol}
          fills={chartFills}
          openOrders={chartOrders}
          decisions={marks}
          selectedDecision={selected}
          onSelectDecision={setSelected}
          initialTimeframe={timeframe}
        />
        <Timeline decisions={decisions} selectedId={selected} onSelect={setSelected} />
      </div>
      {data.kind === "supervise" ? (
        <section className="card" aria-labelledby="allowed-title">
          <h2 id="allowed-title" className="panel-title">
            {t("agents.detail.allowed")}
          </h2>
          <ul className="allowed-list">
            {(data.allowed as { strategy: string; summary: Record<string, string> }[]).map((entry) => (
              <li key={entry.strategy}>
                <code>{entry.strategy}</code> {t("agents.detail.allowedReturn")}: {entry.summary.return_pct ?? "-"}%
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      <div className="research-grid agent-grid">
        <Headroom agent={data} openOrders={openCount} children={childCount} admin={admin} />
        <CostPanel agent={data} averageLatencyMs={averageLatency(decisions)} />
      </div>
      <Tabs
        label={t("agents.detail.tabs")}
        items={tabs}
        value={panel}
        onChange={setPanel}
      />
      {panel === "report" ? <ReportPanel agentId={data.agent_id} /> : null}
      {panel === "children" && data.kind === "supervise" ? <ChildrenPanel agentId={data.agent_id} /> : null}
    </section>
  );
}
