/* The replay's transport (F27): play or pause, step one bar, the speed (a client thing: play asks
   for one bar at a time), jump forward to a time, and the progress through the stored range. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import type { ReplayView } from "../api/replay";
import { REPLAY_SPEEDS, utcMs, localOf, type ReplaySpeed } from "../replay/rules";

export function ReplayControls({
  view,
  playing,
  speed,
  disabled,
  onTogglePlay,
  onSpeed,
  onStep,
  onJump,
}: {
  view: ReplayView;
  playing: boolean;
  speed: ReplaySpeed;
  disabled: boolean;
  onTogglePlay: () => void;
  onSpeed: (speed: ReplaySpeed) => void;
  onStep: () => void;
  onJump: (time: number) => void;
}) {
  const { t } = useTranslation();
  const [jumpTo, setJumpTo] = useState("");
  const jumpMs = utcMs(jumpTo);
  const canJump = !disabled && jumpMs !== null;
  const cursor = view.time === null ? null : localOf(view.time);

  function onJumpSubmit(event: FormEvent) {
    event.preventDefault();
    if (jumpMs !== null) onJump(jumpMs);
  }

  return (
    <div className="replay-controls">
      <div className="replay-transport">
        <button type="button" onClick={onTogglePlay} disabled={disabled || view.at_end}>
          {playing ? t("replay.pause") : t("replay.play")}
        </button>
        <button type="button" onClick={onStep} disabled={disabled || view.at_end}>
          {t("replay.step")}
        </button>
        <label className="field replay-speed">
          <span>{t("replay.speed")}</span>
          <select
            value={speed}
            onChange={(event) => onSpeed(Number(event.target.value) as ReplaySpeed)}
            disabled={disabled}
          >
            {REPLAY_SPEEDS.map((value) => (
              <option key={value} value={value}>
                {t("replay.speedValue", { speed: value })}
              </option>
            ))}
          </select>
        </label>
      </div>
      <form className="replay-jump" onSubmit={onJumpSubmit} noValidate aria-label={t("replay.jumpForm")}>
        <label className="field">
          <span>{t("replay.jumpTo")}</span>
          <input type="datetime-local" value={jumpTo} onChange={(event) => setJumpTo(event.target.value)} />
        </label>
        <button type="submit" disabled={!canJump}>
          {t("replay.jump")}
        </button>
      </form>
      <div className="replay-progress">
        <progress max={Math.max(view.total, 1)} value={view.revealed} aria-label={t("replay.progressLabel")} />
        <p className="hint" data-testid="replay-progress">
          {t("replay.progress", { revealed: view.revealed, total: view.total })}
          {cursor === null ? "" : ` · ${t("replay.cursorTime", { time: cursor })}`}
        </p>
        {view.at_end ? <p className="hint">{t("replay.endOfData")}</p> : null}
      </div>
    </div>
  );
}
