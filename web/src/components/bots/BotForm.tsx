/* One preset bot's settings in Binance's names, with Preview (the levels on the chart, or the planned
   orders), Backtest (a saved run) and Create. The backend checks every setting: its field errors
   show at the input they name, and any other error shows as a notice. Create starts only the
   settings that were previewed last, so what starts is what was shown. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import {
  useBacktestBot,
  usePreviewBot,
  useStartBot,
  type BacktestBody,
  type BotBacktest,
  type BotPreview,
  type BotStart,
  type PreviewBody,
  type StartBody,
} from "../../api/bots";
import {
  DEFAULTS,
  DEFAULT_COINS,
  DEFAULT_FORM,
  fieldMessage,
  type FormValues,
  knownFields,
  paramsOf,
  splitErrors,
  type BotKind,
  type CoinRow,
} from "../../bots/fields";
import { TIMEFRAME_OPTIONS } from "../../research/options";
import { ErrorNotice } from "../ErrorNotice";
import { ChoiceInput, CoinsInput, BotInputs, TextInput, type Errors } from "./BotFields";
import { BacktestView, PreviewView, StartedView } from "./BotResults";
import type { Timeframe } from "../CandleChart";

interface Shown {
  key: string;
  data: BotPreview;
}

export function BotForm({ kind }: { kind: BotKind }) {
  const { t } = useTranslation();
  const [values, setValues] = useState<Record<string, string>>(() => ({ ...DEFAULTS[kind] }));
  const [coins, setCoins] = useState<CoinRow[]>(DEFAULT_COINS);
  const [form, setForm] = useState<FormValues>(DEFAULT_FORM);
  const [failure, setFailure] = useState<unknown>(null);
  const [shown, setShown] = useState<Shown | null>(null);
  const [backtest, setBacktest] = useState<BotBacktest | null>(null);
  const [started, setStarted] = useState<BotStart | null>(null);
  const preview = usePreviewBot();
  const backtesting = useBacktestBot();
  const starting = useStartBot();

  const params = paramsOf(kind, values, coins);
  const hasMarket = kind !== "rebalance";
  const symbol = form.symbol.trim().toUpperCase();
  const key = JSON.stringify({ params, symbol, timeframe: form.timeframe, reference: form.reference_price });
  const fresh = shown !== null && shown.key === key;

  const split = failure === null ? null : splitErrors(failure, knownFields(kind));
  const errors: Errors = {};
  for (const [field, text] of Object.entries(split?.fields ?? {})) {
    errors[field] = fieldMessage(text, t);
  }

  function fail(error: unknown) {
    setFailure(error);
  }

  function previewBody(): PreviewBody {
    if (kind === "rebalance") {
      return { bot: kind, params };
    }
    const reference = form.reference_price.trim();
    return { bot: kind, params, symbol, reference_price: reference === "" ? undefined : reference };
  }

  function runPreview() {
    setFailure(null);
    setStarted(null);
    preview.mutate(previewBody(), {
      onSuccess: (data) => setShown({ key, data }),
      onError: fail,
    });
  }

  function runBacktest() {
    setFailure(null);
    const body: BacktestBody = {
      bot: kind,
      params,
      symbol,
      timeframe: form.timeframe,
      start: form.start,
      end: form.end,
      initial_quote: form.initial_quote,
    };
    backtesting.mutate(body, {
      onSuccess: (result) => setBacktest(result),
      onError: fail,
    });
  }

  function runCreate() {
    if (!fresh || shown === null) {
      return;
    }
    setFailure(null);
    const body: StartBody = { bot: kind, params };
    if (kind !== "rebalance") {
      body.symbol = symbol;
      body.timeframe = form.timeframe;
      body.quote = shown.data.bot === "dca" ? shown.data.round_quote_max : values.investment;
    }
    starting.mutate(body, {
      onSuccess: (result) => setStarted(result),
      onError: fail,
    });
  }

  function change(name: string, value: string) {
    setValues((current) => ({ ...current, [name]: value }));
  }

  function changeForm(name: keyof FormValues, value: string) {
    setForm((current) => ({ ...current, [name]: value }));
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    runPreview();
  }

  const formErrors = (name: string) => errors[name];

  return (
    <form className="card research-form bot-form" aria-labelledby={`bots-${kind}-title`} onSubmit={submit}>
      <h2 id={`bots-${kind}-title`} className="panel-title">
        {t(`bots.kind.${kind}`)}
      </h2>
      <p className="hint">{t(`bots.intro.${kind}`)}</p>

      {hasMarket ? (
        <fieldset className="choice">
          <legend>{t("bots.group.market")}</legend>
          <TextInput
            id={`bots-${kind}-symbol`}
            label={t("bots.label.symbol")}
            help={t("bots.help.symbol")}
            error={formErrors("symbol")}
            value={form.symbol}
            mode="text"
            onChange={(value) => changeForm("symbol", value)}
          />
          <ChoiceInput
            id={`bots-${kind}-timeframe`}
            label={t("bots.label.timeframe")}
            help={t("bots.help.timeframe")}
            error={formErrors("timeframe")}
            value={form.timeframe}
            options={TIMEFRAME_OPTIONS.map((id) => ({ id, text: t(`timeframes.${id}`) }))}
            onChange={(value) => changeForm("timeframe", value)}
          />
          <TextInput
            id={`bots-${kind}-reference`}
            label={t("bots.label.reference")}
            help={t("bots.help.reference")}
            error={formErrors("reference_price")}
            value={form.reference_price}
            onChange={(value) => changeForm("reference_price", value)}
          />
        </fieldset>
      ) : null}

      <fieldset className="choice">
        <legend>{t("bots.group.settings")}</legend>
        {kind === "rebalance" ? (
          <>
            <CoinsInput coins={coins} error={formErrors("coins")} onChange={setCoins} />
            <BotInputs kind={kind} values={values} errors={errors} onChange={change} />
          </>
        ) : (
          <BotInputs kind={kind} values={values} errors={errors} onChange={change} />
        )}
      </fieldset>

      <fieldset className="choice">
        <legend>{t("bots.group.backtest")}</legend>
        <TextInput
          id={`bots-${kind}-start`}
          type="date"
          label={t("bots.label.start")}
          error={formErrors("start")}
          value={form.start}
          onChange={(value) => changeForm("start", value)}
        />
        <TextInput
          id={`bots-${kind}-end`}
          type="date"
          label={t("bots.label.end")}
          error={formErrors("end")}
          value={form.end}
          onChange={(value) => changeForm("end", value)}
        />
        <TextInput
          id={`bots-${kind}-initial`}
          label={t("bots.label.initialQuote")}
          help={t("bots.help.initialQuote")}
          error={formErrors("initial_quote")}
          value={form.initial_quote}
          onChange={(value) => changeForm("initial_quote", value)}
        />
      </fieldset>

      {split?.general && failure !== null ? <ErrorNotice error={failure} /> : null}
      {shown !== null && !fresh ? (
        <p className="hint" role="status">
          {t("bots.stale")}
        </p>
      ) : null}

      <div className="form-actions">
        <button type="submit" className="submit buy" disabled={preview.isPending}>
          {t("bots.action.preview")}
        </button>
        <button type="button" disabled={backtesting.isPending} onClick={runBacktest}>
          {t("bots.action.backtest")}
        </button>
        <button type="button" className="submit sell" disabled={!fresh || starting.isPending} onClick={runCreate}>
          {t("bots.action.create")}
        </button>
      </div>

      <div>
        {fresh && shown !== null ? <PreviewView preview={shown.data} timeframe={form.timeframe as Timeframe} /> : null}
        {backtest !== null ? <BacktestView result={backtest} kind={kind} /> : null}
        {started !== null ? <StartedView started={started} kind={kind} /> : null}
      </div>
    </form>
  );
}
