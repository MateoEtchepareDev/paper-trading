/* The Funding Rate Arbitrage bot (F28 phase B) in Binance's terms: a spot long and a USDT-M futures
   short, delta neutral, collecting funding. The form shows the 3-day rate and the direction, the
   APR, the buffer and the sizing from the preview; a backtest gives the simulated numbers; Start
   opens the legs (or waits for the entry spread); a started bot shows its numbers until End. Only
   Positive Carry runs live, and the margin-long variant is not built, so neither is offered. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import {
  useBacktestFunding,
  usePreviewFunding,
  useStartFunding,
  useStopFunding,
  useFundingState,
  FUNDING_ARB,
  type FundingBacktest,
  type FundingParams,
  type FundingPreview,
  type FundingStarted,
} from "../../api/funding";
import { useLanguage } from "../../i18n/useLanguage";
import { formatDecimal, isDecimal, isPositive } from "../../money/decimal";
import { ErrorNotice } from "../ErrorNotice";

interface FormValues {
  symbol: string;
  investment: string;
  buffer: string;
  leverage: string;
  entry: string;
  exit: string;
  reference: string;
  start: string;
  end: string;
}

const DEFAULTS: FormValues = {
  symbol: "BTCUSDT",
  investment: "1000",
  buffer: "10",
  leverage: "2",
  entry: "-0.1",
  exit: "-0.1",
  reference: "",
  start: "",
  end: "",
};

function paramsOf(values: FormValues): FundingParams {
  return {
    symbol: values.symbol.trim().toUpperCase(),
    investment: values.investment.trim(),
    buffer_pct: values.buffer.trim(),
    leverage: Number(values.leverage),
    entry_spread: values.entry.trim(),
    exit_spread: values.exit.trim(),
  };
}

/* The first problem with the settings, as an i18n key, or null when they can be sent. */
function settingsProblem(values: FormValues): string | null {
  if (values.symbol.trim() === "") {
    return "symbol";
  }
  if (!isDecimal(values.investment) || !isPositive(values.investment)) {
    return "investment";
  }
  const buffer = Number(values.buffer);
  if (!isDecimal(values.buffer) || buffer < 0 || buffer > 90) {
    return "buffer";
  }
  const leverage = Number(values.leverage);
  if (!Number.isInteger(leverage) || leverage < 1 || leverage > 20) {
    return "leverage";
  }
  if (!isDecimal(values.entry) || !isDecimal(values.exit)) {
    return "spread";
  }
  return null;
}

export function FundingArbForm() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const [values, setValues] = useState<FormValues>(DEFAULTS);
  const [preview, setPreview] = useState<FundingPreview | null>(null);
  const [backtest, setBacktest] = useState<FundingBacktest | null>(null);
  const [botId, setBotId] = useState<string | null>(null);
  const [started, setStarted] = useState<FundingStarted | null>(null);
  const previewing = usePreviewFunding();
  const backtesting = useBacktestFunding();
  const starting = useStartFunding();
  const stopping = useStopFunding();
  const state = useFundingState(botId);
  const problem = settingsProblem(values);
  const set = (key: keyof FormValues) => (event: { target: { value: string } }) =>
    setValues((current) => ({ ...current, [key]: event.target.value }));
  const symbol = values.symbol.trim().toUpperCase();
  const problemText = problem === null ? null : t(`bots.funding.problem.${problem}`);
  const referenceOk = isDecimal(values.reference) && isPositive(values.reference);
  const periodOk = values.start.trim() !== "" && values.end.trim() !== "";

  function onPreview(event: FormEvent) {
    event.preventDefault();
    if (problem !== null || !referenceOk) {
      return;
    }
    previewing.mutate(
      { bot: FUNDING_ARB, params: paramsOf(values), symbol, reference_price: values.reference.trim() },
      { onSuccess: (data) => setPreview(data) },
    );
  }

  function onBacktest() {
    if (problem !== null || !periodOk) {
      return;
    }
    backtesting.mutate(
      { bot: FUNDING_ARB, params: paramsOf(values), symbol, timeframe: "1h", start: values.start.trim(), end: values.end.trim() },
      { onSuccess: (data) => setBacktest(data) },
    );
  }

  function onStart() {
    if (problem !== null) {
      return;
    }
    starting.mutate(
      { bot: FUNDING_ARB, params: paramsOf(values) },
      {
        onSuccess: (data) => {
          setStarted(data);
          setBotId(data.bot_id);
        },
      },
    );
  }

  function onEnd() {
    if (botId === null) {
      return;
    }
    stopping.mutate(botId, { onSuccess: (data) => setStarted(data) });
  }

  const shown = state.data?.state ?? started;
  const numbers = state.data?.bot_numbers ?? started?.bot_numbers ?? null;
  const fmt = (value: string | null | undefined) => (value === null || value === undefined ? t("common.dash") : formatDecimal(value, locale));

  return (
    <section className="funding-arb" aria-labelledby="funding-title">
      <h2 id="funding-title" className="panel-title">
        {t("bots.funding.title")}
      </h2>
      <p className="hint">{t("bots.funding.intro")}</p>
      <form onSubmit={onPreview} noValidate aria-label={t("bots.funding.form")} className="bot-form">
        <div className="bot-fields">
          <label className="field">
            <span>{t("bots.funding.symbol")}</span>
            <input value={values.symbol} onChange={set("symbol")} autoComplete="off" aria-invalid={problem === "symbol"} />
          </label>
          <label className="field">
            <span>{t("bots.funding.investment")}</span>
            <input inputMode="decimal" value={values.investment} onChange={set("investment")} aria-invalid={problem === "investment"} />
          </label>
          <label className="field">
            <span>{t("bots.funding.buffer")}</span>
            <input inputMode="decimal" value={values.buffer} onChange={set("buffer")} aria-invalid={problem === "buffer"} />
          </label>
          <label className="field">
            <span>{t("bots.funding.leverage")}</span>
            <input inputMode="numeric" value={values.leverage} onChange={set("leverage")} aria-invalid={problem === "leverage"} />
          </label>
          <label className="field">
            <span>{t("bots.funding.entrySpread")}</span>
            <input inputMode="decimal" value={values.entry} onChange={set("entry")} aria-invalid={problem === "spread"} />
          </label>
          <label className="field">
            <span>{t("bots.funding.exitSpread")}</span>
            <input inputMode="decimal" value={values.exit} onChange={set("exit")} aria-invalid={problem === "spread"} />
          </label>
          <label className="field">
            <span>{t("bots.funding.reference")}</span>
            <input inputMode="decimal" value={values.reference} onChange={set("reference")} aria-describedby="funding-reference-hint" />
          </label>
          <label className="field">
            <span>{t("bots.funding.from")}</span>
            <input value={values.start} onChange={set("start")} autoComplete="off" placeholder="2026-01-01" />
          </label>
          <label className="field">
            <span>{t("bots.funding.to")}</span>
            <input value={values.end} onChange={set("end")} autoComplete="off" placeholder="2026-01-08" />
          </label>
        </div>
        <p className="hint" id="funding-reference-hint">
          {t("bots.funding.referenceHint")}
        </p>
        {problemText !== null ? <p className="hint" role="status">{problemText}</p> : null}
        <div className="bot-actions">
          <button type="submit" className="submit" disabled={problem !== null || !referenceOk || previewing.isPending}>
            {t("bots.funding.preview")}
          </button>
          <button type="button" className="ghost" disabled={problem !== null || !periodOk || backtesting.isPending} onClick={onBacktest}>
            {t("bots.funding.backtest")}
          </button>
          <button type="button" className="submit" disabled={problem !== null || starting.isPending} onClick={onStart}>
            {t("bots.funding.start")}
          </button>
        </div>
      </form>
      {previewing.error ? <ErrorNotice error={previewing.error} /> : null}
      {backtesting.error ? <ErrorNotice error={backtesting.error} /> : null}
      {starting.error ? <ErrorNotice error={starting.error} /> : null}
      {stopping.error ? <ErrorNotice error={stopping.error} /> : null}

      {preview !== null ? (
        <dl className="bot-numbers funding-preview" aria-label={t("bots.funding.previewTitle")}>
          <div>
            <dt>{t("bots.funding.rate3d")}</dt>
            <dd>{formatDecimal(preview.rate_3d, locale, 6)}</dd>
          </div>
          <div>
            <dt>{t("bots.funding.direction")}</dt>
            <dd>{preview.direction === null ? t("common.dash") : t(`bots.funding.dir.${preview.direction}`)}</dd>
          </div>
          <div>
            <dt>{t("bots.funding.apr")}</dt>
            <dd>{formatDecimal(preview.apr, locale, 4)}</dd>
          </div>
          <div>
            <dt>{t("bots.funding.buffer")}</dt>
            <dd>{fmt(preview.buffer)}</dd>
          </div>
          <div>
            <dt>{t("bots.funding.deployed")}</dt>
            <dd>{fmt(preview.deployed)}</dd>
          </div>
          <div>
            <dt>{t("bots.funding.quantity")}</dt>
            <dd>{fmt(preview.quantity)}</dd>
          </div>
          <div>
            <dt>{t("bots.funding.notional")}</dt>
            <dd>{fmt(preview.notional)}</dd>
          </div>
        </dl>
      ) : null}

      {backtest !== null ? (
        <dl className="bot-numbers funding-backtest" aria-label={t("bots.funding.backtestTitle")}>
          <div>
            <dt>{t("bots.funding.state")}</dt>
            <dd>{t(`bots.funding.stateValue.${backtest.state}`)}</dd>
          </div>
          <div>
            <dt>{t("bots.funding.periods")}</dt>
            <dd>{formatDecimal(String(backtest.periods), locale, 0)}</dd>
          </div>
          <NumberRows numbers={backtest.bot_numbers} />
        </dl>
      ) : null}

      {started !== null ? (
        <section className="funding-live" aria-labelledby="funding-live-title">
          <h3 id="funding-live-title" className="panel-title">
            {t("bots.funding.running", { id: started.bot_id })}
          </h3>
          <p className="hint" role="status">
            {t(`bots.funding.status.${shown?.status ?? started.status}`)}
            {shown?.reason ? ` · ${shown.reason}` : ""}
          </p>
          <dl className="bot-numbers">
            <div>
              <dt>{t("bots.funding.quantity")}</dt>
              <dd>{fmt(shown?.quantity)}</dd>
            </div>
            <div>
              <dt>{t("bots.funding.spotNotional")}</dt>
              <dd>{fmt(shown?.spot_notional)}</dd>
            </div>
            <div>
              <dt>{t("bots.funding.futuresNotional")}</dt>
              <dd>{fmt(shown?.futures_notional)}</dd>
            </div>
            <div>
              <dt>{t("bots.funding.liquidation")}</dt>
              <dd>{fmt(shown?.liquidation_price)}</dd>
            </div>
            <div>
              <dt>{t("bots.funding.periodsCollected")}</dt>
              <dd>{fmt(shown?.funding_periods === undefined ? null : String(shown.funding_periods))}</dd>
            </div>
          </dl>
          {numbers !== null ? <dl className="bot-numbers"><NumberRows numbers={numbers} /></dl> : null}
          <button type="button" className="ghost" disabled={stopping.isPending} onClick={onEnd}>
            {t("bots.funding.end")}
          </button>
        </section>
      ) : null}
    </section>
  );
}

function NumberRows({ numbers }: { numbers: Partial<Record<"funding_collected" | "basis_pnl" | "fees" | "net" | "apr", string>> }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const keys = ["funding_collected", "basis_pnl", "fees", "net", "apr"] as const;
  return (
    <>
      {keys.map((key) => {
        const value = numbers[key];
        return (
          <div key={key}>
            <dt>{t(`bots.funding.num.${key}`)}</dt>
            <dd>{value === undefined ? t("common.dash") : formatDecimal(value, locale, key === "apr" ? 4 : 8)}</dd>
          </div>
        );
      })}
    </>
  );
}
