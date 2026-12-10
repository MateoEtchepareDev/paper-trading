/* Start a backtest from the web with the same request the MCP tool and REST use. Parameters are
   edited as JSON; errors from the backend show at the field they name, with their hint. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { ApiError } from "../api/client";
import { useStartRun, useSymbols, type Run, type RunInput } from "../api/research";
import { TIMEFRAME_OPTIONS } from "../research/options";
import { assetClassOf } from "../research/assets";
import { AssetClassBadge } from "./AssetClassBadge";
import { ErrorNotice } from "./ErrorNotice";

export interface BacktestPrefill {
  strategy?: string;
  symbol?: string;
  timeframe?: string;
  start?: string;
  end?: string;
  params?: string;
}

type Field = "strategy" | "symbol" | "timeframe" | "start" | "end" | "params";
const FIELDS: readonly Field[] = ["strategy", "symbol", "timeframe", "start", "end", "params"];
const F: Record<Field, Field> = { strategy: "strategy", symbol: "symbol", timeframe: "timeframe", start: "start", end: "end", params: "params" };

function parseParams(text: string): Record<string, unknown> | null {
  try {
    const value: unknown = text.trim() === "" ? {} : JSON.parse(text);
    return typeof value === "object" && value !== null && !Array.isArray(value)
      ? (value as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

export function BacktestForm({
  prefill,
  onStarted,
}: {
  prefill: BacktestPrefill;
  onStarted: (run: Run) => void;
}) {
  const { t } = useTranslation();
  const start = useStartRun();
  const symbols = useSymbols();
  const [strategy, setStrategy] = useState(prefill.strategy ?? "");
  const [symbol, setSymbol] = useState(prefill.symbol ?? "BTCUSDT");
  const [timeframe, setTimeframe] = useState(prefill.timeframe ?? "1h");
  const [from, setFrom] = useState(prefill.start ?? "");
  const [to, setTo] = useState(prefill.end ?? "");
  const [params, setParams] = useState(prefill.params ?? "{}");
  const [magnifier, setMagnifier] = useState(false);
  const [localError, setLocalError] = useState<Field | null>(null);

  const apiField = (error: unknown): Field | null => {
    if (!(error instanceof ApiError)) return null;
    const location = error.details.location;
    return FIELDS.find((field) => field === location) ?? null;
  };
  const fieldError = localError ?? apiField(start.error);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const parsed = parseParams(params);
    if (parsed === null) {
      setLocalError("params");
      return;
    }
    setLocalError(null);
    const body: RunInput = {
      market: "spot",
      strategy: strategy.trim() === "" ? null : strategy.trim(),
      code: null,
      symbol: symbol.trim().toUpperCase(),
      timeframe,
      start: from.trim(),
      end: to.trim(),
      params: parsed,
      initial_quote: 10000,
      bar_magnifier: magnifier,
      seed: 0,
    };
    start.mutate(body, { onSuccess: (run) => onStarted(run) });
  }

  const message = (field: Field) =>
    fieldError === field ? (
      <span className="field-error" role="alert">
        {localError === field
          ? t("research.form.paramsJson")
          : t(`research.form.hint.${field}`)}
      </span>
    ) : null;

  return (
    <form className="card research-form" aria-label={t("research.form.backtestTitle")} onSubmit={submit}>
      <h2 className="panel-title">{t("research.form.backtestTitle")}</h2>
      <label className="field">
        <span>{t("research.form.strategy")}</span>
        <input value={strategy} onChange={(e) => setStrategy(e.target.value)} placeholder={t("research.form.strategyExample")} />
        {message(F.strategy)}
      </label>
      <label className="field">
        <span>{t("research.form.symbol")}</span>
        <input value={symbol} onChange={(e) => setSymbol(e.target.value)} />
        {message(F.symbol)}
      </label>
      <AssetClassBadge assetClass={assetClassOf(symbols.data, symbol)} />
      <label className="field">
        <span>{t("research.form.timeframe")}</span>
        <select value={timeframe} onChange={(e) => setTimeframe(e.target.value)}>
          {TIMEFRAME_OPTIONS.map((id) => (
            <option key={id} value={id}>
              {t(`timeframes.${id}`)}
            </option>
          ))}
        </select>
        {message(F.timeframe)}
      </label>
      <label className="field">
        <span>{t("research.form.start")}</span>
        <input value={from} onChange={(e) => setFrom(e.target.value)} placeholder={t("research.form.dateExample")} />
        {message(F.start)}
      </label>
      <label className="field">
        <span>{t("research.form.end")}</span>
        <input value={to} onChange={(e) => setTo(e.target.value)} placeholder={t("research.form.dateExample")} />
        {message(F.end)}
      </label>
      <label className="field">
        <span>{t("research.form.params")}</span>
        <textarea
          rows={4}
          value={params}
          spellCheck={false}
          onChange={(e) => setParams(e.target.value)}
          aria-describedby="params-hint"
        />
        <span id="params-hint" className="hint">
          {t("research.form.paramsHint")}
        </span>
        {message(F.params)}
      </label>
      <label className="toggle">
        <input
          type="checkbox"
          role="switch"
          checked={magnifier}
          aria-describedby="magnifier-hint"
          onChange={(e) => setMagnifier(e.target.checked)}
        />
        <span>{t("research.form.magnifier")}</span>
      </label>
      <span id="magnifier-hint" className="hint">
        {t("research.form.magnifierHint")}
      </span>
      {start.isError ? <ErrorNotice error={start.error} /> : null}
      <button type="submit" className="submit buy" disabled={start.isPending}>
        {start.isPending ? t("research.form.running") : t("research.form.run")}
      </button>
    </form>
  );
}
