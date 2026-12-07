/* The paged tables under a run: round trips, orders, fills and the strategy log. Each row of the
   trades table can centre the chart on its trade. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useRunPart, type RoundTrip } from "../api/research";
import type { Fill, Order } from "../api/types";
import { formatDateTime } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";
import { RUN_PAGE } from "../research/options";
import { Pager } from "./Pager";
import { Tabs } from "./Tabs";

type Part = "trades" | "orders" | "fills" | "logs";

export function RunTables({ runId, onFocusTrade }: { runId: string; onFocusTrade: (time: number) => void }) {
  const { t } = useTranslation();
  const [part, setPart] = useState<Part>("trades");
  return (
    <section aria-labelledby="run-tables-title">
      <h2 id="run-tables-title" className="panel-title">
        {t("research.runTables.title")}
      </h2>
      <Tabs
        label={t("research.runTables.title")}
        items={(["trades", "orders", "fills", "logs"] as const).map((id) => ({ id, label: t(`research.runTables.${id}`) }))}
        value={part}
        onChange={setPart}
      />
      {part === "trades" ? <TradesTable runId={runId} onFocusTrade={onFocusTrade} /> : null}
      {part === "orders" ? <OrdersTable runId={runId} /> : null}
      {part === "fills" ? <FillsTable runId={runId} /> : null}
      {part === "logs" ? <LogsList runId={runId} /> : null}
    </section>
  );
}

function Empty({ text }: { text: string }) {
  return <p className="empty">{text}</p>;
}

function TradesTable({ runId, onFocusTrade }: { runId: string; onFocusTrade: (time: number) => void }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const [offset, setOffset] = useState(0);
  const page = useRunPart<RoundTrip>(runId, "trades", offset, RUN_PAGE);
  const rows = page.data?.items ?? [];
  if (page.data && page.data.total === 0) return <Empty text={t("research.runTables.none")} />;
  return (
    <>
      <div className="table-wrap">
        <table>
          <caption className="sr-only">{t("research.runTables.trades")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("research.trades.direction")}</th>
              <th scope="col">{t("research.trades.entry")}</th>
              <th scope="col">{t("research.trades.exit")}</th>
              <th scope="col" className="num">{t("research.trades.entryPrice")}</th>
              <th scope="col" className="num">{t("research.trades.exitPrice")}</th>
              <th scope="col" className="num">{t("research.trades.pnl")}</th>
              <th scope="col" className="num">{t("research.trades.bars")}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((trade) => (
              <tr key={`${trade.entry_time}-${trade.exit_time}`} className="clickable" onClick={() => onFocusTrade(trade.entry_time)}>
                <td>{t(`research.direction.${trade.direction}`)}</td>
                <td>{formatDateTime(trade.entry_time, locale)}</td>
                <td>{formatDateTime(trade.exit_time, locale)}</td>
                <td className="num">{trade.entry_price.toLocaleString(locale)}</td>
                <td className="num">{trade.exit_price.toLocaleString(locale)}</td>
                <td className="num">{trade.pnl.toLocaleString(locale, { maximumFractionDigits: 2 })}</td>
                <td className="num">{trade.bars}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Pager offset={offset} limit={RUN_PAGE} total={page.data?.total ?? 0} onChange={setOffset} />
    </>
  );
}

function OrdersTable({ runId }: { runId: string }) {
  const { t } = useTranslation();
  const [offset, setOffset] = useState(0);
  const page = useRunPart<Order>(runId, "orders", offset, RUN_PAGE);
  if (page.data && page.data.total === 0) return <Empty text={t("research.runTables.none")} />;
  return (
    <>
      <div className="table-wrap">
        <table>
          <caption className="sr-only">{t("research.runTables.orders")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("research.orders.side")}</th>
              <th scope="col">{t("research.orders.type")}</th>
              <th scope="col">{t("research.orders.status")}</th>
              <th scope="col" className="num">{t("research.orders.price")}</th>
              <th scope="col" className="num">{t("research.orders.executed")}</th>
            </tr>
          </thead>
          <tbody>
            {(page.data?.items ?? []).map((order) => (
              <tr key={order.order_id}>
                <td>{t(`side.${order.side}`)}</td>
                <td>{t(`orderType.${order.type}`)}</td>
                <td>{order.status}</td>
                <td className="num">{order.price ?? t("research.missing")}</td>
                <td className="num">{order.executed_qty}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Pager offset={offset} limit={RUN_PAGE} total={page.data?.total ?? 0} onChange={setOffset} />
    </>
  );
}

function FillsTable({ runId }: { runId: string }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const [offset, setOffset] = useState(0);
  const page = useRunPart<Fill>(runId, "fills", offset, RUN_PAGE);
  if (page.data && page.data.total === 0) return <Empty text={t("research.runTables.none")} />;
  return (
    <>
      <div className="table-wrap">
        <table>
          <caption className="sr-only">{t("research.runTables.fills")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("research.fills.time")}</th>
              <th scope="col">{t("research.orders.side")}</th>
              <th scope="col" className="num">{t("research.orders.price")}</th>
              <th scope="col" className="num">{t("research.fills.qty")}</th>
              <th scope="col" className="num">{t("research.fills.commission")}</th>
            </tr>
          </thead>
          <tbody>
            {(page.data?.items ?? []).map((fill) => (
              <tr key={fill.trade_id}>
                <td>{formatDateTime(fill.time, locale)}</td>
                <td>{t(`side.${fill.side}`)}</td>
                <td className="num">{fill.price}</td>
                <td className="num">{fill.qty}</td>
                <td className="num">
                  {fill.commission} {fill.commission_asset}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Pager offset={offset} limit={RUN_PAGE} total={page.data?.total ?? 0} onChange={setOffset} />
    </>
  );
}

function LogsList({ runId }: { runId: string }) {
  const { t } = useTranslation();
  const [offset, setOffset] = useState(0);
  const page = useRunPart<string>(runId, "logs", offset, RUN_PAGE);
  if (page.data && page.data.total === 0) return <Empty text={t("research.runTables.none")} />;
  return (
    <>
      <ol className="log-lines">
        {(page.data?.items ?? []).map((line, index) => (
          <li key={`${offset}-${index}`}>
            <code>{line}</code>
          </li>
        ))}
      </ol>
      <Pager offset={offset} limit={RUN_PAGE} total={page.data?.total ?? 0} onChange={setOffset} />
    </>
  );
}
