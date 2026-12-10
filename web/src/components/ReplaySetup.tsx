/* The form that starts a replay (F27): the symbol, the timeframe, the range of stored candles, the
   bar the replay starts on, the starting wallet and the bar magnifier. The range end is filled in
   from the start, and the person can change it. Times are UTC. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { useStartReplay, type ReplayView } from "../api/replay";
import { DEFAULT_SYMBOL, DEFAULT_WALLET, REPLAY_TIMEFRAMES, defaultRangeEnd, startBody } from "../replay/rules";
import { ErrorNotice } from "./ErrorNotice";

export function ReplaySetup({ onStarted }: { onStarted: (view: ReplayView) => void }) {
  const { t } = useTranslation();
  const start = useStartReplay();
  const [symbol, setSymbol] = useState(DEFAULT_SYMBOL);
  const [timeframe, setTimeframe] = useState<string>("1h");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [at, setAt] = useState("");
  const [wallet, setWallet] = useState(DEFAULT_WALLET);
  const [magnifier, setMagnifier] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

  function onStartChange(value: string) {
    setFrom(value);
    setTo(defaultRangeEnd(value));
  }

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    const built = startBody({ symbol, timeframe, start: from, end: to, at, wallet }, magnifier);
    if ("problem" in built) {
      setProblem(t(built.problem));
      return;
    }
    setProblem(null);
    start.mutate(built.body, {
      onSuccess: (view) => onStarted(view),
    });
  }

  return (
    <section className="replay-setup" aria-labelledby="replay-setup-title">
      <h2 id="replay-setup-title" className="panel-title">
        {t("replay.setup")}
      </h2>
      <p className="hint">{t("replay.intro")}</p>
      <form onSubmit={onSubmit} noValidate aria-label={t("replay.setupForm")}>
        <div className="replay-setup-grid">
          <label className="field">
            <span>{t("replay.symbol")}</span>
            <input value={symbol} onChange={(event) => setSymbol(event.target.value)} autoComplete="off" />
          </label>
          <label className="field">
            <span>{t("replay.timeframe")}</span>
            <select value={timeframe} onChange={(event) => setTimeframe(event.target.value)}>
              {REPLAY_TIMEFRAMES.map((value) => (
                <option key={value} value={value}>
                  {value}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>{t("replay.rangeFrom")}</span>
            <input type="datetime-local" value={from} onChange={(event) => onStartChange(event.target.value)} />
          </label>
          <label className="field">
            <span>{t("replay.rangeTo")}</span>
            <input type="datetime-local" value={to} onChange={(event) => setTo(event.target.value)} />
          </label>
          <label className="field">
            <span>{t("replay.startAt")}</span>
            <input type="datetime-local" value={at} onChange={(event) => setAt(event.target.value)} />
          </label>
          <label className="field">
            <span>{t("replay.startWallet")}</span>
            <input inputMode="decimal" value={wallet} onChange={(event) => setWallet(event.target.value)} autoComplete="off" />
          </label>
        </div>
        <label className="replay-check">
          <input type="checkbox" checked={magnifier} onChange={(event) => setMagnifier(event.target.checked)} />
          <span>{t("replay.magnifier")}</span>
        </label>
        <button type="submit" className="submit" disabled={start.isPending}>
          {t("replay.start")}
        </button>
      </form>
      {problem !== null ? (
        <p className="notice" role="alert">
          {problem}
        </p>
      ) : null}
      {start.error ? <ErrorNotice error={start.error} /> : null}
    </section>
  );
}
