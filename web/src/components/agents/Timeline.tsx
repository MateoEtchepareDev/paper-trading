/* The journal beside the chart: each decision with its time, action, confidence, reasoning, the
   orders and children it linked, the refusals with their limit, the tool calls, tokens, latency and
   the outcome. Selecting an entry highlights its chart marker, and a marker selects its entry. */
import { useEffect, useState } from "react";
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";

import type { AgentDecision } from "../../api/agents";
import { useLanguage } from "../../i18n/useLanguage";
import { formatDateTime } from "../../format/format";
import { actionKey, decisionDomId } from "../../agents/markers";
import { ClampedText } from "./ClampedText";
import { TextDialog } from "./TextDialog";

function outcomeText(decision: AgentDecision, t: TFunction): string {
  const outcome = decision.outcome;
  if (outcome === null || outcome === undefined) {
    return t("agents.timeline.outcomePending");
  }
  const hit = outcome.hit_4h;
  const verdict = hit === null || hit === undefined ? t("agents.timeline.outcomePending") : hit ? t("agents.timeline.hit") : t("agents.timeline.miss");
  return t("agents.timeline.outcome", {
    verdict,
    move1h: outcome.move_1h ?? t("agents.missing"),
    move4h: outcome.move_4h ?? t("agents.missing"),
    pnl: outcome.pnl ?? t("agents.missing"),
  });
}

export function Timeline({
  decisions,
  selectedId,
  onSelect,
}: {
  decisions: readonly AgentDecision[];
  selectedId: number | null;
  onSelect: (id: number) => void;
}) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const [briefing, setBriefing] = useState<AgentDecision | null>(null);

  useEffect(() => {
    if (selectedId === null) return;
    const node = document.getElementById(decisionDomId(selectedId));
    node?.scrollIntoView?.({ block: "nearest" });
  }, [selectedId]);

  if (decisions.length === 0) {
    return <p className="hint">{t("agents.timeline.empty")}</p>;
  }

  return (
    <section className="timeline card" aria-labelledby="timeline-title">
      <h2 id="timeline-title" className="panel-title">
        {t("agents.timeline.title")}
      </h2>
      <ol className="timeline-list" aria-label={t("agents.timeline.title")}>
        {decisions.map((decision) => {
          const selected = decision.decision_id === selectedId;
          return (
            <li key={decision.decision_id} id={decisionDomId(decision.decision_id)} data-decision-id={decision.decision_id} className={selected ? "decision selected" : "decision"}>
              <button
                type="button"
                className="decision-head"
                aria-pressed={selected}
                onClick={() => onSelect(decision.decision_id)}
              >
                <time dateTime={new Date(decision.time).toISOString()}>{formatDateTime(decision.time, locale)}</time>{" "}
                <strong>{t(actionKey(decision.action))}</strong>
                {decision.confidence !== null ? (
                  <span className="hint"> {t("agents.timeline.confidence", { value: decision.confidence })}</span>
                ) : null}
                <span className="hint"> {t(`agents.trigger.${decision.trigger}`, { defaultValue: decision.trigger })}</span>
              </button>
              <ClampedText text={decision.reasoning} />
              <dl className="facts compact">
                <dt>{t("agents.timeline.orders")}</dt>
                <dd>
                  {decision.orders_placed.length + decision.orders_cancelled.length === 0
                    ? t("agents.missing")
                    : [...decision.orders_placed.map((id) => `#${id}`), ...decision.orders_cancelled.map((id) => `x#${id}`)].join(", ")}
                </dd>
                <dt>{t("agents.timeline.children")}</dt>
                <dd>{decision.children.length === 0 ? t("agents.missing") : decision.children.join(", ")}</dd>
                <dt>{t("agents.timeline.tokens")}</dt>
                <dd>
                  {decision.tokens_in ?? t("agents.missing")} / {decision.tokens_out ?? t("agents.missing")}
                </dd>
                <dt>{t("agents.timeline.latency")}</dt>
                <dd>{decision.latency_ms === null ? t("agents.missing") : t("agents.timeline.ms", { value: decision.latency_ms })}</dd>
                <dt>{t("agents.timeline.outcomeLabel")}</dt>
                <dd>{outcomeText(decision, t)}</dd>
              </dl>
              {decision.refusals.length > 0 ? (
                <ul className="log-lines refusals">
                  {decision.refusals.map((refusal, index) => (
                    <li key={index}>
                      <strong>{t("agents.timeline.refused", { limit: refusal.limit ?? t("agents.missing") })}</strong>{" "}
                      {refusal.message ?? ""} {refusal.hint ?? ""}
                    </li>
                  ))}
                </ul>
              ) : null}
              {decision.tool_calls.length > 0 ? (
                <ul className="log-lines tool-calls">
                  {decision.tool_calls.map((call, index) => (
                    <li key={index}>
                      <code>{call.name ?? ""}</code>
                      <ClampedText text={call.arguments ?? ""} />
                      <ClampedText text={call.result ?? ""} />
                    </li>
                  ))}
                </ul>
              ) : null}
              <button type="button" className="link-button" onClick={() => setBriefing(decision)}>
                {t("agents.timeline.briefing")}
              </button>
            </li>
          );
        })}
      </ol>
      {briefing !== null ? (
        <TextDialog
          title={t("agents.timeline.briefingTitle", { time: formatDateTime(briefing.time, locale) })}
          text={briefing.briefing_text ?? t("agents.timeline.noBriefing")}
          onClose={() => setBriefing(null)}
        />
      ) : null}
    </section>
  );
}
