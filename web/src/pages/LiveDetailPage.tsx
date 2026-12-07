/* One live run: the equity curve, the candle chart with its fills (the same chart as Spot), the risk
   stops, orders, fills, events and the stop reason. Opened from the sub-wallet link on Wallet. */
import { useMemo } from "react";
import { useParams, Link } from "react-router";
import { useTranslation } from "react-i18next";

import { useLiveEquity, useLiveEvents, useLiveFills, useLiveOrders, useLiveRun } from "../api/research";
import type { Fill } from "../api/types";
import { CandleChart, type ChartLevel } from "../components/CandleChart";
import { EquityChart } from "../components/EquityChart";
import { ErrorNotice } from "../components/ErrorNotice";
import { RunErrorNotice } from "../components/RunErrorNotice";
import { formatDateTime } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";
import { multiply } from "../money/decimal";
import { liveEventKey } from "../research/notices";

export function LiveDetailPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const { id = "" } = useParams();
  const run = useLiveRun(id);
  const equity = useLiveEquity(id);
  const fills = useLiveFills(id);
  const orders = useLiveOrders(id);
  const events = useLiveEvents(id);

  const data = run.data;
  const curve = useMemo(
    () => (equity.data ?? []).map((p) => ({ time: p.time, value: Number(p.equity) })),
    [equity.data],
  );
  const chartFills = useMemo<Fill[]>(
    () =>
      data === undefined
        ? []
        : (fills.data ?? []).map((fill) => ({
            ...fill,
            symbol: data.symbol,
            is_maker: false,
            quote_qty: multiply(fill.price, fill.qty),
          })),
    [fills.data, data],
  );

  const levels = useMemo<ChartLevel[]>(() => {
    if (data === undefined) {
      return [];
    }
    const out: ChartLevel[] = [];
    if (data.stop_below !== null) {
      out.push({ price: Number(data.stop_below), title: t("research.live.levels.stopBelow"), tone: "down" });
    }
    if (data.stop_above !== null) {
      out.push({ price: Number(data.stop_above), title: t("research.live.levels.stopAbove"), tone: "up" });
    }
    return out;
  }, [data, t]);

  if (run.isError) {
    return (
      <section aria-labelledby="page-title">
        <h1 id="page-title">{t("research.liveDetail.title")}</h1>
        <ErrorNotice error={run.error} />
      </section>
    );
  }
  if (!data) {
    return <p>{t("research.loading")}</p>;
  }

  return (
    <section aria-labelledby="page-title">
      <p>
        <Link to="/live">{t("research.liveDetail.back")}</Link>
      </p>
      <h1 id="page-title">{data.label}</h1>
      <dl className="facts">
        <dt>{t("research.live.status")}</dt>
        <dd>{t(`research.live.statuses.${data.status}`, { defaultValue: data.status })}</dd>
        <dt>{t("research.live.realized")}</dt>
        <dd>{data.realized}</dd>
        <dt>{t("research.live.unrealized")}</dt>
        <dd>{data.unrealized}</dd>
        <dt>{t("research.live.return")}</dt>
        <dd>{data.return_pct}%</dd>
        <dt>{t("research.live.startValue")}</dt>
        <dd>{data.start_value}</dd>
        <dt>{t("research.live.started")}</dt>
        <dd>{formatDateTime(data.created, locale)}</dd>
        <dt>{t("research.live.stopReason")}</dt>
        <dd>{data.stop_reason ?? t("research.missing")}</dd>
      </dl>
      {data.error ? <RunErrorNotice error={data.error as unknown as { code: string; message: string; hint?: string | null }} /> : null}
      <h2>{t("research.live.stops")}</h2>
      <dl className="facts">
        <dt>{t("research.live.stopLoss")}</dt>
        <dd>{data.stop_loss_pct === null ? t("research.missing") : `${data.stop_loss_pct}%`}</dd>
        <dt>{t("research.live.takeProfit")}</dt>
        <dd>{data.take_profit_pct === null ? t("research.missing") : `${data.take_profit_pct}%`}</dd>
        <dt>{t("research.live.stopBelow")}</dt>
        <dd>{data.stop_below ?? t("research.missing")}</dd>
        <dt>{t("research.live.stopAbove")}</dt>
        <dd>{data.stop_above ?? t("research.missing")}</dd>
      </dl>
      <div className="research-grid">
        {curve.length > 0 ? <EquityChart points={curve} label={t("research.live.chart", { run: data.label })} /> : null}
        <CandleChart symbol={data.symbol} fills={chartFills} openOrders={orders.data ?? []} levels={levels} />
      </div>
      <h2>{t("research.live.fills")}</h2>
      <ul className="log-lines">
        {(fills.data ?? []).map((fill) => (
          <li key={fill.trade_id}>
            {formatDateTime(fill.time, locale)} {t(`side.${fill.side}`)} {fill.qty} @ {fill.price}
          </li>
        ))}
      </ul>
      <h2>{t("research.live.orders")}</h2>
      <ul className="log-lines">
        {(orders.data ?? []).map((order) => (
          <li key={order.order_id}>
            {t(`side.${order.side}`)} {t(`orderType.${order.type}`)} {order.price ?? ""} {order.status}
          </li>
        ))}
      </ul>
      <h2>{t("research.live.events")}</h2>
      <ol className="log-lines">
        {(events.data ?? []).map((event, index) => (
          <li key={`${event.time}-${index}`}>
            {formatDateTime(event.time, locale)} {t(liveEventKey(event.kind), { defaultValue: event.kind })}{" "}
            {event.detail}
          </li>
        ))}
      </ol>
    </section>
  );
}
