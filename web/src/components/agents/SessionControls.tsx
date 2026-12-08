/* Pause, resume and stop one session. Stop asks first whether to close the positions. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import type { AgentRow } from "../../api/agents";
import { usePauseAgent, useResumeAgent, useStopAgent } from "../../api/agents";
import { ConfirmDialog } from "../ConfirmDialog";
import { ErrorNotice } from "../ErrorNotice";

export function SessionControls({ agent }: { agent: AgentRow }) {
  const { t } = useTranslation();
  const pause = usePauseAgent(agent.agent_id);
  const resume = useResumeAgent(agent.agent_id);
  const stop = useStopAgent(agent.agent_id);
  const [asking, setAsking] = useState(false);
  const [close, setClose] = useState(false);
  const live = agent.status === "running" || agent.status === "paused";
  const error = pause.error ?? resume.error ?? stop.error;
  const busy = pause.isPending || resume.isPending || stop.isPending;

  return (
    <div className="session-controls">
      {agent.status === "running" ? (
        <button type="button" className="ghost" disabled={busy} onClick={() => pause.mutate()}>
          {t("agents.actions.pause")}
        </button>
      ) : null}
      {agent.status === "paused" ? (
        <button type="button" disabled={busy} onClick={() => resume.mutate()}>
          {t("agents.actions.resume")}
        </button>
      ) : null}
      {live ? (
        <button type="button" className="ghost" disabled={busy} onClick={() => setAsking(true)}>
          {t("agents.actions.stop")}
        </button>
      ) : null}
      {error ? <ErrorNotice error={error} /> : null}
      {asking ? (
        <ConfirmDialog
          title={t("agents.actions.stopTitle", { id: agent.agent_id })}
          confirmLabel={t("agents.actions.stopConfirm")}
          disabled={stop.isPending}
          onCancel={() => setAsking(false)}
          onConfirm={() =>
            stop.mutate(close, {
              onSuccess: () => setAsking(false),
            })
          }
        >
          <p>{t("agents.actions.stopExplain")}</p>
          <label className="toggle">
            <input type="checkbox" checked={close} onChange={(e) => setClose(e.target.checked)} />
            <span>{t("agents.actions.closePositions")}</span>
          </label>
        </ConfirmDialog>
      ) : null}
    </div>
  );
}
