/* Bar replay (F27): a replay on stored candles, in the trading layout. The session id is in the
   address (?replay=...), so a reload keeps the cursor. Play asks the server for one bar at a time at
   the chosen speed; Space plays or pauses and the Right arrow steps one bar. Stop saves the replay
   as a run. */
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router";

import {
  useReplayBars,
  useReplayFills,
  useReplaySession,
  useStepReplay,
  useJumpReplay,
  useStopReplay,
  type ReplayView,
} from "../api/replay";
import { ErrorNotice } from "../components/ErrorNotice";
import { ReplayChart } from "../components/ReplayChart";
import { ReplayControls } from "../components/ReplayControls";
import { ReplayFillRows } from "../components/ReplayFillRows";
import { ReplayOrderForm } from "../components/ReplayOrderForm";
import { ReplaySetup } from "../components/ReplaySetup";
import { isTyping, keyAction, speedInterval, DEFAULT_SPEED, type ReplaySpeed } from "../replay/rules";

const PARAM = "replay";

export function ReplayPage() {
  const { t } = useTranslation();
  const [params, setParams] = useSearchParams();
  const id = params.get(PARAM);
  const session = useReplaySession(id);

  function startNew() {
    setParams({});
  }

  if (id === null) {
    return (
      <section aria-labelledby="page-title" className="replay-page">
        <h1 id="page-title">{t("replay.title")}</h1>
        <ReplaySetup onStarted={(view) => setParams({ [PARAM]: view.replay_id })} />
      </section>
    );
  }
  if (session.isError) {
    return (
      <section aria-labelledby="page-title" className="replay-page">
        <h1 id="page-title">{t("replay.title")}</h1>
        <ErrorNotice error={session.error} />
        <button type="button" onClick={startNew}>
          {t("replay.newReplay")}
        </button>
      </section>
    );
  }
  if (session.data === undefined) {
    return (
      <section aria-labelledby="page-title" className="replay-page">
        <h1 id="page-title">{t("replay.title")}</h1>
        <p className="hint">{t("common.loading")}</p>
      </section>
    );
  }
  return <ReplaySession view={session.data} onNew={startNew} />;
}

function ReplaySession({ view, onNew }: { view: ReplayView; onNew: () => void }) {
  const { t } = useTranslation();
  const id = view.replay_id;
  const closed = view.status !== "open";
  const bars = useReplayBars(id, view.revealed);
  const fills = useReplayFills(id, view.revealed);
  const step = useStepReplay(id);
  const jump = useJumpReplay(id);
  const stop = useStopReplay(id);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<ReplaySpeed>(DEFAULT_SPEED);
  const running = playing && !closed && !view.at_end;
  const { mutate: stepBy, isPending: stepping } = step;
  const busy = jump.isPending || stop.isPending;

  useEffect(() => {
    if (!running || stepping) return;
    const timer = window.setTimeout(() => {
      stepBy(1, { onError: () => setPlaying(false) });
    }, speedInterval(speed));
    return () => window.clearTimeout(timer);
  }, [running, stepping, speed, view.revealed, stepBy]);

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (isTyping(event.target) || closed) return;
      const action = keyAction(event.key);
      if (action === "toggle") {
        event.preventDefault();
        setPlaying((current) => !current);
      } else if (action === "step" && !view.at_end) {
        event.preventDefault();
        stepBy(1);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [closed, view.at_end, stepBy]);

  const runId = view.run_id;
  const errors = [step.error, jump.error, stop.error];

  return (
    <section aria-labelledby="page-title" className="replay-page">
      <header className="replay-head">
        <h1 id="page-title">{t("replay.title")}</h1>
        <p className="hint">
          {t("replay.session", { symbol: view.symbol, timeframe: view.timeframe })}
          {closed ? ` · ${t("replay.stoppedTag")}` : ""}
        </p>
        <p className="hint">{t("replay.keys")}</p>
      </header>
      <div className="replay-grid">
        <div className="replay-main">
          <ReplayChart bars={bars.data?.bars ?? []} symbol={view.symbol} timeframe={view.timeframe} />
          <ReplayControls
            view={view}
            playing={running}
            speed={speed}
            disabled={closed || busy}
            onTogglePlay={() => setPlaying((current) => !current)}
            onSpeed={setSpeed}
            onStep={() => stepBy(1)}
            onJump={(time) => jump.mutate(time)}
          />
          <ReplayFillRows fills={fills.data?.fills ?? []} loading={fills.isPending} />
          <div className="replay-end">
            {closed ? null : (
              <button type="button" className="submit" onClick={() => stop.mutate()} disabled={busy}>
                {t("replay.stop")}
              </button>
            )}
          </div>
        </div>
        <div className="replay-side">
          <ReplayOrderForm view={view} closed={closed} />
        </div>
      </div>
      {closed && runId === null ? <p className="notice" role="status">{t("replay.closedNotice")}</p> : null}
      {runId !== null ? (
        <p className="notice" role="status">
          {t("replay.saved")} <Link to={`/runs/${encodeURIComponent(runId)}`}>{t("replay.viewRun")}</Link>
        </p>
      ) : null}
      {errors.map((error, index) => (error ? <ErrorNotice key={index} error={error} /> : null))}
      <button type="button" onClick={onNew}>
        {t("replay.newReplay")}
      </button>
    </section>
  );
}
