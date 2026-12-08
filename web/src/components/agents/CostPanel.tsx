/* Calls and tokens today against the caps, the average latency and the failures in a row. */
import { useTranslation } from "react-i18next";

import type { AgentRow } from "../../api/agents";

export function CostPanel({ agent, averageLatencyMs }: { agent: AgentRow; averageLatencyMs: number | null }) {
  const { t } = useTranslation();
  const b = agent.builtin;
  return (
    <section className="card" aria-labelledby="cost-title">
      <h2 id="cost-title" className="panel-title">
        {t("agents.cost.title")}
      </h2>
      {b === null || b === undefined ? (
        <p className="hint">{t("agents.cost.external")}</p>
      ) : (
        <dl className="facts">
          <dt>{t("agents.cost.calls")}</dt>
          <dd>
            {String(b.calls_today)} / {String(b.call_cap)}
          </dd>
          <dt>{t("agents.cost.tokens")}</dt>
          <dd>
            {String(b.tokens_today)} / {String(b.token_cap)}
          </dd>
          <dt>{t("agents.cost.latency")}</dt>
          <dd>{averageLatencyMs === null ? t("agents.missing") : t("agents.timeline.ms", { value: averageLatencyMs })}</dd>
          <dt>{t("agents.cost.failures")}</dt>
          <dd>{String(b.failures_in_row)}</dd>
          <dt>{t("agents.cost.model")}</dt>
          <dd>
            {b.model === null || b.model === undefined ? t("agents.missing") : `${String(b.model)} (${String(b.model_host)})`}
          </dd>
        </dl>
      )}
    </section>
  );
}
