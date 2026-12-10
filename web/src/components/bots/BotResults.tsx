/* What a bot form shows after Preview, Backtest and Create: the levels on the candle chart with their
   table (grid, DCA), or the planned orders (rebalancing); the saved backtest's numbers with the link
   to its run; and the started bot with the link to its live page or session. */
import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import { Link } from "react-router";

import type { BotBacktest, BotPreview, BotStart, DcaPreview, GridPreview, RebalancePreview } from "../../api/bots";
import { warningText } from "../../bots/fields";
import { decimalText, rowsFor, type NumberRow } from "../../bots/numbers";
import { useLanguage } from "../../i18n/useLanguage";
import { CandleChart, type ChartLevel, type Timeframe } from "../CandleChart";

function Numbers({ rows, label }: { rows: NumberRow[]; label: string }) {
  return (
    <dl className="bot-numbers" aria-label={label}>
      {rows.map((item) => (
        <div key={item.label}>
          <dt>{item.label}</dt>
          <dd>{item.value}</dd>
        </div>
      ))}
    </dl>
  );
}

function GridPreviewView({ preview, timeframe }: { preview: GridPreview; timeframe: Timeframe }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const reference = Number(preview.reference_price);
  const levels: ChartLevel[] = preview.levels.map((text): ChartLevel => {
    const price = Number(text);
    return { price, title: String(t("bots.chart.grid")), tone: price > reference ? "down" : "up" };
  });
  const rows: NumberRow[] = [
    { label: String(t("bots.pv.quotePerGrid")), value: decimalText(preview.quote_per_grid, locale, t) },
    { label: String(t("bots.pv.grossProfit")), value: decimalText(preview.profit_per_grid_gross, locale, t) },
    { label: String(t("bots.pv.netProfit")), value: decimalText(preview.profit_per_grid_net, locale, t) },
    { label: String(t("bots.pv.funds")), value: decimalText(preview.funds_needed, locale, t) },
    { label: String(t("bots.pv.baseToBuy")), value: decimalText(preview.base_to_buy, locale, t) },
  ];
  return (
    <>
      <Numbers rows={rows} label={String(t("bots.preview.numbers"))} />
      {preview.warnings.map((text) => (
        <p key={text} className="notice-line" role="status">
          {warningText(text, t)}
        </p>
      ))}
      <CandleChart symbol={preview.symbol} fills={[]} openOrders={[]} levels={levels} initialTimeframe={timeframe} />
      <table className="data" aria-label={String(t("bots.preview.levels"))}>
        <thead>
          <tr>
            <th scope="col">{t("bots.table.level")}</th>
            <th scope="col">{t("bots.table.price")}</th>
          </tr>
        </thead>
        <tbody>
          {preview.levels.map((text, index) => (
            <tr key={`${index}-${text}`}>
              <th scope="row">{index + 1}</th>
              <td>{decimalText(text, locale, t)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function DcaPreviewView({ preview, timeframe }: { preview: DcaPreview; timeframe: Timeframe }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const levels: ChartLevel[] = preview.dca_levels.map((level): ChartLevel => ({
    price: Number(level.trigger),
    title: String(t("bots.chart.dca", { index: level.index })),
    tone: "down",
  }));
  const rows: NumberRow[] = [
    { label: String(t("bots.pv.baseOrder")), value: decimalText(preview.base_order, locale, t) },
    { label: String(t("bots.pv.roundMax")), value: decimalText(preview.round_quote_max, locale, t) },
    { label: String(t("bots.pv.reference")), value: decimalText(preview.reference_price, locale, t) },
  ];
  return (
    <>
      <Numbers rows={rows} label={String(t("bots.preview.numbers"))} />
      <CandleChart symbol={preview.symbol} fills={[]} openOrders={[]} levels={levels} initialTimeframe={timeframe} />
      <table className="data" aria-label={String(t("bots.preview.dcaLevels"))}>
        <thead>
          <tr>
            <th scope="col">{t("bots.table.dca")}</th>
            <th scope="col">{t("bots.table.trigger")}</th>
            <th scope="col">{t("bots.table.size")}</th>
            <th scope="col">{t("bots.table.cumulative")}</th>
          </tr>
        </thead>
        <tbody>
          {preview.dca_levels.map((level) => (
            <tr key={level.index}>
              <th scope="row">{level.index}</th>
              <td>{decimalText(level.trigger, locale, t)}</td>
              <td>{decimalText(level.size, locale, t)}</td>
              <td>{decimalText(level.cumulative_pct, locale, t)}%</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function RebalancePreviewView({ preview }: { preview: RebalancePreview }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const trigger =
    preview.trigger === "time"
      ? String(t("bots.pv.every", { interval: preview.interval }))
      : String(t("bots.pv.threshold"));
  const targets = Object.entries(preview.targets)
    .map(([coin, percent]) => `${coin} ${percent}%`)
    .join(", ");
  const rows: NumberRow[] = [
    { label: String(t("bots.pv.investment")), value: `${decimalText(preview.investment, locale, t)} ${preview.quote}` },
    { label: String(t("bots.pv.targets")), value: targets },
    { label: String(t("bots.pv.trigger")), value: trigger },
  ];
  return (
    <>
      <Numbers rows={rows} label={String(t("bots.preview.numbers"))} />
      {preview.orders.length === 0 ? <p className="hint">{t("bots.preview.noOrders")}</p> : null}
      {preview.orders.length > 0 ? (
        <table className="data" aria-label={String(t("bots.preview.orders"))}>
          <thead>
            <tr>
              <th scope="col">{t("bots.table.symbol")}</th>
              <th scope="col">{t("bots.table.side")}</th>
              <th scope="col">{t("bots.table.quantity")}</th>
              <th scope="col">{t("bots.table.price")}</th>
            </tr>
          </thead>
          <tbody>
            {preview.orders.map((order, index) => (
              <tr key={`${order.symbol}-${index}`}>
                <th scope="row">{order.symbol}</th>
                <td>{t(`bots.side.${order.side}`)}</td>
                <td>{decimalText(order.quantity, locale, t)}</td>
                <td>{decimalText(order.price, locale, t)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </>
  );
}

export function PreviewView({ preview, timeframe }: { preview: BotPreview; timeframe: Timeframe }) {
  if (preview.bot === "grid") {
    return <GridPreviewView preview={preview} timeframe={timeframe} />;
  }
  if (preview.bot === "dca") {
    return <DcaPreviewView preview={preview} timeframe={timeframe} />;
  }
  if (preview.bot === "rebalance") {
    return <RebalancePreviewView preview={preview} />;
  }
  return null;
}

export function BacktestView({ result, kind }: { result: BotBacktest; kind: "grid" | "dca" | "rebalance" }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  return (
    <section className="bot-result" aria-labelledby="bot-backtest-title">
      <h3 id="bot-backtest-title" className="panel-title">
        {t("bots.backtest.title")}
      </h3>
      <p className="hint">{t(`bots.runStatus.${result.status}`, { defaultValue: result.status })}</p>
      <Numbers rows={rowsFor(kind, result.bot_numbers, t, locale)} label={String(t("bots.backtest.numbers"))} />
      {result.warnings.length > 0 ? <p className="hint">{t("bots.backtest.warnings", { count: result.warnings.length })}</p> : null}
      <p>
        <Link to={`/runs/${encodeURIComponent(result.run_id)}`}>{t("bots.backtest.open")}</Link>
      </p>
    </section>
  );
}

function startedRows(kind: "grid" | "dca" | "rebalance", started: BotStart, t: TFunction, locale: string): NumberRow[] {
  if (kind !== "rebalance") {
    return rowsFor(kind, started.bot_numbers, t, locale);
  }
  return [
    { label: String(t("bots.num.equity")), value: decimalText(started.bot_numbers.equity, locale, t) },
    { label: String(t("bots.num.total")), value: decimalText(started.bot_numbers.pnl, locale, t) },
  ];
}

export function StartedView({ started, kind }: { started: BotStart; kind: "grid" | "dca" | "rebalance" }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const target = kind === "rebalance" ? `/agents/${encodeURIComponent(started.run_id)}` : `/live/${encodeURIComponent(started.run_id)}`;
  return (
    <section className="bot-result" aria-labelledby="bot-started-title">
      <h3 id="bot-started-title" className="panel-title">
        {t("bots.started.title")}
      </h3>
      <p role="status">{t("bots.started.text", { id: started.run_id })}</p>
      <Numbers rows={startedRows(kind, started, t, locale)} label={String(t("bots.started.numbers"))} />
      <p>
        <Link to={target}>{t("bots.started.open")}</Link>
      </p>
    </section>
  );
}
