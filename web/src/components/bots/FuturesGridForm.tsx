/* The Futures Grid bot (F26 B2): its settings in Binance's names, Preview (the levels, the leverage
   and the margin of each level), Backtest (a saved run with its numbers) and Create (the live bot,
   whose numbers refresh below). The backend checks each setting; its error shows as a notice.
   Create starts only the settings that were previewed last, so what starts is what was shown. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import {
  useBacktestBot,
  useBotNumbers,
  usePreviewBot,
  useStartBot,
  type BotBacktest,
  type BotStart,
  type FuturesGridPreview,
} from "../../api/bots";
import { useLanguage } from "../../i18n/useLanguage";
import {
  DEFAULT_FUTURES_GRID,
  FUTURES_DIRECTIONS,
  FUTURES_MODES,
  FUTURES_ON_STOP,
  futuresGridParams,
  futuresGridProblems,
  futuresGridRows,
  type FuturesGridValues,
} from "../../bots/futuresGrid";
import { decimalText, type NumberRow } from "../../bots/numbers";
import { TIMEFRAME_OPTIONS } from "../../research/options";
import { ErrorNotice } from "../ErrorNotice";
import { ChoiceInput, TextInput } from "./BotFields";

interface Shown {
  key: string;
  data: FuturesGridPreview;
}

export function FuturesGridForm() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const [values, setValues] = useState<FuturesGridValues>(DEFAULT_FUTURES_GRID);
  const [failure, setFailure] = useState<unknown>(null);
  const [shown, setShown] = useState<Shown | null>(null);
  const [backtest, setBacktest] = useState<BotBacktest | null>(null);
  const [started, setStarted] = useState<BotStart | null>(null);
  const preview = usePreviewBot();
  const backtesting = useBacktestBot();
  const starting = useStartBot();
  const numbers = useBotNumbers(started?.run_id ?? "", started !== null);

  const params = futuresGridParams(values);
  const symbol = values.symbol.trim().toUpperCase();
  const problems = futuresGridProblems(values);
  const key = JSON.stringify({ params, symbol, timeframe: values.timeframe, reference: values.reference });
  const fresh = shown !== null && shown.key === key;

  function change(name: keyof FuturesGridValues, value: string) {
    setValues((current) => ({ ...current, [name]: value }));
  }

  function runPreview() {
    setFailure(null);
    setStarted(null);
    const reference = values.reference.trim();
    preview.mutate(
      { bot: "futures_grid", params, symbol, reference_price: reference === "" ? undefined : reference },
      {
        onSuccess: (data) => setShown({ key, data: data as FuturesGridPreview }),
        onError: (error) => setFailure(error),
      },
    );
  }

  function runBacktest() {
    setFailure(null);
    backtesting.mutate(
      {
        bot: "futures_grid",
        params,
        symbol,
        timeframe: values.timeframe,
        start: values.start,
        end: values.end,
        initial_quote: values.investment,
      },
      {
        onSuccess: (result) => setBacktest(result),
        onError: (error) => setFailure(error),
      },
    );
  }

  function runCreate() {
    if (!fresh) {
      return;
    }
    setFailure(null);
    starting.mutate(
      { bot: "futures_grid", params, symbol, timeframe: values.timeframe, quote: values.investment },
      {
        onSuccess: (result) => setStarted(result),
        onError: (error) => setFailure(error),
      },
    );
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (problems.size > 0) {
      return;
    }
    runPreview();
  }

  const errorText = (name: string) => {
    const found = problems.get(name);
    return found === undefined ? undefined : String(t(found));
  };
  const options = (names: readonly string[], scope: string) =>
    names.map((id) => ({ id, text: String(t(`futuresGrid.option.${scope}.${id}`)) }));
  const liveRows: NumberRow[] | null = numbers.data ? futuresGridRows(numbers.data.bot_numbers, t, locale) : null;

  return (
    <form className="card research-form bot-form" aria-labelledby="bots-futures-grid-title" onSubmit={submit} noValidate>
      <h2 id="bots-futures-grid-title" className="panel-title">
        {t("bots.kind.futures_grid")}
      </h2>
      <p className="hint">{t("bots.intro.futures_grid")}</p>

      <fieldset className="choice">
        <legend>{t("bots.group.market")}</legend>
        <TextInput
          id="bots-futures-grid-symbol"
          label={t("bots.label.symbol")}
          help={t("bots.help.symbol")}
          error={errorText("symbol")}
          value={values.symbol}
          mode="text"
          onChange={(value) => change("symbol", value)}
        />
        <ChoiceInput
          id="bots-futures-grid-timeframe"
          label={t("bots.label.timeframe")}
          help={t("bots.help.timeframe")}
          value={values.timeframe}
          options={TIMEFRAME_OPTIONS.map((id) => ({ id, text: t(`timeframes.${id}`) }))}
          onChange={(value) => change("timeframe", value)}
        />
        <TextInput
          id="bots-futures-grid-reference"
          label={t("bots.label.reference")}
          help={t("bots.help.reference")}
          value={values.reference}
          onChange={(value) => change("reference", value)}
        />
      </fieldset>

      <fieldset className="choice">
        <legend>{t("bots.group.settings")}</legend>
        <ChoiceInput
          id="bots-futures-grid-direction"
          label={t("futuresGrid.label.direction")}
          help={t("futuresGrid.help.direction")}
          value={values.direction}
          options={options(FUTURES_DIRECTIONS, "direction")}
          onChange={(value) => change("direction", value)}
        />
        <TextInput
          id="bots-futures-grid-investment"
          label={t("futuresGrid.label.investment")}
          help={t("futuresGrid.help.investment")}
          error={errorText("investment")}
          value={values.investment}
          onChange={(value) => change("investment", value)}
        />
        <TextInput
          id="bots-futures-grid-leverage"
          label={t("futuresGrid.label.leverage")}
          help={t("futuresGrid.help.leverage")}
          error={errorText("leverage")}
          value={values.leverage}
          mode="numeric"
          onChange={(value) => change("leverage", value)}
        />
        <TextInput
          id="bots-futures-grid-lower"
          label={t("futuresGrid.label.lowerPrice")}
          error={errorText("lowerPrice")}
          value={values.lowerPrice}
          onChange={(value) => change("lowerPrice", value)}
        />
        <TextInput
          id="bots-futures-grid-upper"
          label={t("futuresGrid.label.upperPrice")}
          error={errorText("upperPrice")}
          value={values.upperPrice}
          onChange={(value) => change("upperPrice", value)}
        />
        <TextInput
          id="bots-futures-grid-grids"
          label={t("futuresGrid.label.grids")}
          help={t("futuresGrid.help.grids")}
          error={errorText("grids")}
          value={values.grids}
          mode="numeric"
          onChange={(value) => change("grids", value)}
        />
        <ChoiceInput
          id="bots-futures-grid-mode"
          label={t("futuresGrid.label.mode")}
          help={t("futuresGrid.help.mode")}
          value={values.mode}
          options={options(FUTURES_MODES, "mode")}
          onChange={(value) => change("mode", value)}
        />
        <TextInput
          id="bots-futures-grid-trigger"
          label={t("futuresGrid.label.triggerPrice")}
          help={t("futuresGrid.help.triggerPrice")}
          value={values.triggerPrice}
          onChange={(value) => change("triggerPrice", value)}
        />
        <TextInput
          id="bots-futures-grid-upper-stop"
          label={t("futuresGrid.label.upperStop")}
          help={t("futuresGrid.help.stops")}
          value={values.upperStopPrice}
          onChange={(value) => change("upperStopPrice", value)}
        />
        <TextInput
          id="bots-futures-grid-lower-stop"
          label={t("futuresGrid.label.lowerStop")}
          help={t("futuresGrid.help.stops")}
          value={values.lowerStopPrice}
          onChange={(value) => change("lowerStopPrice", value)}
        />
        <ChoiceInput
          id="bots-futures-grid-on-stop"
          label={t("futuresGrid.label.onStop")}
          help={t("futuresGrid.help.onStop")}
          value={values.onStop}
          options={options(FUTURES_ON_STOP, "onStop")}
          onChange={(value) => change("onStop", value)}
        />
      </fieldset>

      <fieldset className="choice">
        <legend>{t("bots.group.backtest")}</legend>
        <TextInput
          id="bots-futures-grid-start"
          type="date"
          label={t("bots.label.start")}
          value={values.start}
          onChange={(value) => change("start", value)}
        />
        <TextInput
          id="bots-futures-grid-end"
          type="date"
          label={t("bots.label.end")}
          value={values.end}
          onChange={(value) => change("end", value)}
        />
      </fieldset>

      {failure !== null ? <ErrorNotice error={failure} /> : null}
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
        {fresh && shown !== null ? <FuturesGridPreviewView preview={shown.data} /> : null}
        {backtest !== null ? (
          <section aria-labelledby="futures-grid-backtest-title">
            <h3 id="futures-grid-backtest-title">{t("futuresGrid.backtest.title")}</h3>
            <p className="hint">
              {t("futuresGrid.backtest.bars", { count: backtest.bars, symbol: backtest.symbol })}
            </p>
            <NumberList rows={futuresGridRows(backtest.bot_numbers, t, locale)} />
            {backtest.warnings.map((warning) => (
              <p className="hint" key={warning}>
                {warning}
              </p>
            ))}
          </section>
        ) : null}
        {started !== null ? (
          <section aria-labelledby="futures-grid-live-title" role="status">
            <h3 id="futures-grid-live-title">{t("futuresGrid.live.title", { symbol: started.symbol })}</h3>
            <p className="hint">{t("futuresGrid.live.started")}</p>
            {liveRows === null ? <p className="hint">{t("futuresGrid.live.waiting")}</p> : <NumberList rows={liveRows} />}
          </section>
        ) : null}
      </div>
    </form>
  );
}

function NumberList({ rows }: { rows: NumberRow[] }) {
  return (
    <dl className="summary">
      {rows.map((row) => (
        <div key={row.label}>
          <dt>{row.label}</dt>
          <dd className="num">{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function FuturesGridPreviewView({ preview }: { preview: FuturesGridPreview }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const text = (value: string) => decimalText(value, locale, t);
  return (
    <section aria-labelledby="futures-grid-preview-title">
      <h3 id="futures-grid-preview-title">{t("futuresGrid.preview.title")}</h3>
      <dl className="summary">
        <div>
          <dt>{t("futuresGrid.preview.levels")}</dt>
          <dd className="num">{preview.levels.map(text).join(", ")}</dd>
        </div>
        <div>
          <dt>{t("futuresGrid.preview.leverage")}</dt>
          <dd className="num">{`${preview.leverage}x`}</dd>
        </div>
        <div>
          <dt>{t("futuresGrid.preview.notional")}</dt>
          <dd className="num">{text(preview.notional_per_level)}</dd>
        </div>
        <div>
          <dt>{t("futuresGrid.preview.margin")}</dt>
          <dd className="num">{text(preview.margin_per_level)}</dd>
        </div>
        <div>
          <dt>{t("futuresGrid.preview.profitNet")}</dt>
          <dd className="num">{text(preview.profit_per_grid_net)}</dd>
        </div>
        <div>
          <dt>{t("futuresGrid.preview.initialMargin")}</dt>
          <dd className="num">{text(preview.initial_margin)}</dd>
        </div>
      </dl>
      {preview.warnings.map((warning) => (
        <p className="hint" key={warning}>
          {warning}
        </p>
      ))}
    </section>
  );
}
