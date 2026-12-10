/* Start a live run on the same rules as the MCP tool: the run limit and the free balance are
   shown, and the backend's error shows at the field it names. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "../api/client";
import { useStartLive, type LiveRun, type StartLiveInput } from "../api/research";
import { useWallet } from "../api/trading";
import { useSettings } from "../api/queries";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal } from "../money/decimal";
import { TIMEFRAME_OPTIONS } from "../research/options";
import { quoteAssetOf } from "../research/format";
import { ErrorNotice } from "./ErrorNotice";

type Field =
  | "strategy"
  | "symbol"
  | "timeframe"
  | "quote"
  | "stop_loss_pct"
  | "take_profit_pct"
  | "stop_below"
  | "stop_above";
const FIELDS: readonly Field[] = [
  "strategy",
  "symbol",
  "timeframe",
  "quote",
  "stop_loss_pct",
  "take_profit_pct",
  "stop_below",
  "stop_above",
];
const F: Record<Field, Field> = {
  strategy: "strategy",
  symbol: "symbol",
  timeframe: "timeframe",
  quote: "quote",
  stop_loss_pct: "stop_loss_pct",
  take_profit_pct: "take_profit_pct",
  stop_below: "stop_below",
  stop_above: "stop_above",
};

export function LiveStartForm({ onStarted, activeRuns }: { onStarted: (run: LiveRun) => void; activeRuns: number }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const settings = useSettings();
  const wallet = useWallet("spot");
  const start = useStartLive();
  const [strategy, setStrategy] = useState("");
  const [symbol, setSymbol] = useState("BTCUSDT");
  const [timeframe, setTimeframe] = useState("1h");
  const [budget, setBudget] = useState("100");
  const [stopLoss, setStopLoss] = useState("");
  const [takeProfit, setTakeProfit] = useState("");
  const [stopBelow, setStopBelow] = useState("");
  const [stopAbove, setStopAbove] = useState("");

  const quote = quoteAssetOf(symbol, (wallet.data ?? []).map((row) => row.asset));
  const free = wallet.data?.find((row) => row.asset === quote)?.free ?? "0";
  const limit = settings.data?.limits.max_live_runs ?? 0;
  const apiField = start.error instanceof ApiError ? start.error.details.location : undefined;
  const failed = FIELDS.find((field) => field === apiField) ?? null;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const body: StartLiveInput = {
      market: "spot",
      strategy: strategy.trim() === "" ? null : strategy.trim(),
      code: null,
      symbol: symbol.trim().toUpperCase(),
      timeframe,
      quote: budget.trim(),
      base: null,
      params: null,
      seed: 0,
      stop_loss_pct: stopLoss.trim() === "" ? null : stopLoss.trim(),
      take_profit_pct: takeProfit.trim() === "" ? null : takeProfit.trim(),
      stop_above: stopAbove.trim() === "" ? null : stopAbove.trim(),
      stop_below: stopBelow.trim() === "" ? null : stopBelow.trim(),
    };
    start.mutate(body, { onSuccess: (run) => onStarted(run) });
  }

  const at = (field: Field) =>
    failed === field ? (
      <span className="field-error" role="alert">
        {t(`research.form.hint.${field}`)}
      </span>
    ) : null;

  return (
    <form className="card research-form" aria-label={t("research.live.startTitle")} onSubmit={submit}>
      <h2 className="panel-title">{t("research.live.startTitle")}</h2>
      <p className="hint" data-testid="live-capacity">
        {t("research.live.capacity", {
          active: activeRuns,
          limit,
          free: formatDecimal(free, locale, 8),
          asset: quote,
        })}
      </p>
      <label className="field">
        <span>{t("research.form.strategy")}</span>
        <input value={strategy} onChange={(e) => setStrategy(e.target.value)} placeholder={t("research.form.strategyExample")} />
        {at(F.strategy)}
      </label>
      <label className="field">
        <span>{t("research.form.symbol")}</span>
        <input value={symbol} onChange={(e) => setSymbol(e.target.value)} />
        {at(F.symbol)}
      </label>
      <label className="field">
        <span>{t("research.form.timeframe")}</span>
        <select value={timeframe} onChange={(e) => setTimeframe(e.target.value)}>
          {TIMEFRAME_OPTIONS.map((id) => (
            <option key={id} value={id}>
              {t(`timeframes.${id}`)}
            </option>
          ))}
        </select>
        {at(F.timeframe)}
      </label>
      <label className="field">
        <span>{t("research.live.budget")}</span>
        <input inputMode="decimal" value={budget} onChange={(e) => setBudget(e.target.value)} />
        {at(F.quote)}
      </label>
      <label className="field">
        <span>{t("research.live.stopLoss")}</span>
        <input inputMode="decimal" value={stopLoss} onChange={(e) => setStopLoss(e.target.value)} />
        {at(F.stop_loss_pct)}
      </label>
      <label className="field">
        <span>{t("research.live.takeProfit")}</span>
        <input inputMode="decimal" value={takeProfit} onChange={(e) => setTakeProfit(e.target.value)} />
        {at(F.take_profit_pct)}
      </label>
      <label className="field">
        <span>{t("research.live.stopBelow")}</span>
        <input inputMode="decimal" value={stopBelow} onChange={(e) => setStopBelow(e.target.value)} />
        {at(F.stop_below)}
      </label>
      <label className="field">
        <span>{t("research.live.stopAbove")}</span>
        <input inputMode="decimal" value={stopAbove} onChange={(e) => setStopAbove(e.target.value)} />
        {at(F.stop_above)}
      </label>
      {start.isError ? <ErrorNotice error={start.error} /> : null}
      <button type="submit" className="submit buy" disabled={start.isPending}>
        {t("research.live.start")}
      </button>
    </form>
  );
}
