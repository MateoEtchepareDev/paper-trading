/* The futures tables (F25): positions across every symbol with the liquidation price and the
   margin ratio, each with a reduce-only close; open orders and order history for the page's
   symbol, with cancel on the open ones; and the futures wallet ledger. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import {
  useCancelFuturesOrder,
  useFuturesFunding,
  useFuturesOrders,
  usePlaceFuturesOrder,
  type FundingRow,
} from "../api/futures";
import { useLedger } from "../api/trading";
import type { FuturesPosition, LedgerRow, Order } from "../api/types";
import { formatDateTime, formatPercent } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal } from "../money/decimal";
import { closeBody, sideOfSize, type PositionSide } from "../trading/futures";
import { DataTable, type Column } from "./DataTable";
import { ErrorNotice } from "./ErrorNotice";
import { Tabs } from "./Tabs";

type Tab = "positions" | "open" | "history" | "funding" | "transactions";

export function FuturesPanel({
  symbol,
  positions,
  hedge,
}: {
  symbol: string;
  positions: readonly FuturesPosition[];
  hedge: boolean;
}) {
  const { t } = useTranslation();
  const [tab, setTab] = useState<Tab>("positions");
  return (
    <section className="futures-panel" aria-label={t("futures.tables")}>
      <Tabs
        label={t("futures.tables")}
        items={[
          { id: "positions", label: t("futures.positions") },
          { id: "open", label: t("futures.openOrders") },
          { id: "history", label: t("futures.history") },
          { id: "funding", label: t("futures.funding") },
          { id: "transactions", label: t("futures.transactions") },
        ]}
        value={tab}
        onChange={setTab}
      />
      {tab === "positions" ? <PositionsView positions={positions} hedge={hedge} /> : null}
      {tab === "open" ? <OrdersView symbol={symbol} status="open" /> : null}
      {tab === "history" ? <OrdersView symbol={symbol} status="history" /> : null}
      {tab === "funding" ? <FundingView symbol={symbol} /> : null}
      {tab === "transactions" ? <TransactionsView /> : null}
    </section>
  );
}

function PositionsView({ positions, hedge }: { positions: readonly FuturesPosition[]; hedge: boolean }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const place = usePlaceFuturesOrder();
  const fmt = (value: string | null) => (value === null ? t("common.dash") : formatDecimal(value, locale));
  const closeSide = (position: FuturesPosition): PositionSide => (hedge ? sideOfSize(position.size) : "BOTH");

  const columns: Column<FuturesPosition>[] = [
    { key: "symbol", label: t("futures.symbol"), sort: "text", value: (p) => p.symbol, render: (p) => p.symbol },
    {
      key: "side",
      label: t("futures.side"),
      sort: "text",
      value: (p) => sideOfSize(p.size),
      render: (p) => (sideOfSize(p.size) === "SHORT" ? t("futures.short") : t("futures.long")),
    },
    { key: "size", label: t("futures.size"), sort: "decimal", value: (p) => p.size, align: "end", render: (p) => fmt(p.size) },
    { key: "entry", label: t("futures.entry"), sort: "decimal", value: (p) => p.entry_price, align: "end", render: (p) => fmt(p.entry_price) },
    { key: "mark", label: t("futures.mark"), sort: "decimal", value: (p) => p.mark_price, align: "end", render: (p) => fmt(p.mark_price) },
    {
      key: "liquidation",
      label: t("futures.liquidation"),
      sort: "decimal",
      value: (p) => p.liquidation_price ?? "0",
      align: "end",
      render: (p) => fmt(p.liquidation_price),
    },
    { key: "margin", label: t("futures.margin"), sort: "decimal", value: (p) => p.margin, align: "end", render: (p) => fmt(p.margin) },
    {
      key: "ratio",
      label: t("futures.marginRatio"),
      sort: "decimal",
      value: (p) => p.margin_ratio,
      align: "end",
      render: (p) => formatPercent(Number(p.margin_ratio), locale),
    },
    {
      key: "pnl",
      label: t("futures.unrealized"),
      sort: "decimal",
      value: (p) => p.unrealized_usdt,
      align: "end",
      render: (p) => fmt(p.unrealized_usdt),
    },
    {
      key: "close",
      label: t("futures.action"),
      render: (p) => (
        <button
          type="button"
          className="ghost"
          aria-label={t("futures.closeAria", { symbol: p.symbol })}
          disabled={place.isPending}
          onClick={() => place.mutate(closeBody(p.symbol, p.size, closeSide(p)))}
        >
          {t("futures.close")}
        </button>
      ),
    },
  ];
  return (
    <>
      {place.error ? <ErrorNotice error={place.error} /> : null}
      <DataTable caption={t("futures.positions")} columns={columns} rows={positions} rowKey={(p) => `${p.symbol}-${p.side}`} empty={t("futures.noPositions")} />
    </>
  );
}

function OrdersView({ symbol, status }: { symbol: string; status: "open" | "history" }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const orders = useFuturesOrders(status, symbol);
  const cancel = useCancelFuturesOrder();
  const fmt = (value: string | null) => (value === null ? t("common.dash") : formatDecimal(value, locale));
  const columns: Column<Order>[] = [
    { key: "time", label: t("futures.time"), sort: "decimal", value: (o) => String(o.time), render: (o) => formatDateTime(o.time, locale) },
    { key: "symbol", label: t("futures.symbol"), sort: "text", value: (o) => o.symbol, render: (o) => o.symbol },
    { key: "side", label: t("order.side"), sort: "text", value: (o) => o.side, render: (o) => t(`side.${o.side}`) },
    { key: "type", label: t("order.type"), sort: "text", value: (o) => o.type, render: (o) => t(`orderType.${o.type}`) },
    { key: "price", label: t("order.price"), sort: "decimal", value: (o) => o.price ?? "0", align: "end", render: (o) => fmt(o.price) },
    { key: "stop", label: t("order.stopPrice"), sort: "decimal", value: (o) => o.stop_price ?? "0", align: "end", render: (o) => fmt(o.stop_price) },
    { key: "qty", label: t("order.quantity"), sort: "decimal", value: (o) => o.orig_qty, align: "end", render: (o) => fmt(o.orig_qty) },
    { key: "status", label: t("futures.status"), sort: "text", value: (o) => o.status, render: (o) => t(`status.${o.status}`, { defaultValue: o.status }) },
  ];
  if (status === "open") {
    columns.push({
      key: "cancel",
      label: t("futures.action"),
      render: (o) => (
        <button type="button" className="ghost" aria-label={t("futures.cancelAria", { id: o.order_id })} disabled={cancel.isPending} onClick={() => cancel.mutate(o.order_id)}>
          {t("futures.cancel")}
        </button>
      ),
    });
  }
  const rows = orders.data ?? [];
  return (
    <>
      {orders.isError ? <ErrorNotice error={orders.error} /> : null}
      {cancel.error ? <ErrorNotice error={cancel.error} /> : null}
      <DataTable caption={status === "open" ? t("futures.openOrders") : t("futures.history")} columns={columns} rows={rows} rowKey={(o) => String(o.order_id)} empty={t("futures.noOrders")} />
    </>
  );
}

function FundingView({ symbol }: { symbol: string }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const funding = useFuturesFunding(symbol);
  const columns: Column<FundingRow>[] = [
    { key: "time", label: t("futures.time"), sort: "decimal", value: (r) => String(r.time), render: (r) => formatDateTime(r.time, locale) },
    { key: "symbol", label: t("futures.symbol"), sort: "text", value: (r) => r.symbol, render: (r) => r.symbol },
    { key: "rate", label: t("futures.fundingRate"), sort: "decimal", value: (r) => r.rate, align: "end", render: (r) => formatDecimal(r.rate, locale, 6) },
    { key: "mark", label: t("futures.mark"), sort: "decimal", value: (r) => r.mark, align: "end", render: (r) => formatDecimal(r.mark, locale) },
    { key: "amount", label: t("futures.fundingAmount"), sort: "decimal", value: (r) => r.amount, align: "end", render: (r) => formatDecimal(r.amount, locale) },
  ];
  return (
    <>
      {funding.isError ? <ErrorNotice error={funding.error} /> : null}
      <DataTable caption={t("futures.funding")} columns={columns} rows={funding.data ?? []} rowKey={(r) => `${r.time}-${r.symbol}`} empty={t("futures.noFunding")} />
    </>
  );
}

function TransactionsView() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const ledger = useLedger("futures", 0);
  const columns: Column<LedgerRow>[] = [
    { key: "time", label: t("futures.time"), sort: "decimal", value: (r) => String(r.time), render: (r) => formatDateTime(r.time, locale) },
    { key: "kind", label: t("futures.ledgerKind"), sort: "text", value: (r) => r.kind, render: (r) => t(`ledger.${r.kind}`, { defaultValue: r.kind }) },
    { key: "asset", label: t("futures.asset"), sort: "text", value: (r) => r.asset, render: (r) => r.asset },
    { key: "free", label: t("ledger.free"), sort: "decimal", value: (r) => r.free_delta, align: "end", render: (r) => formatDecimal(r.free_delta, locale) },
    { key: "locked", label: t("ledger.locked"), sort: "decimal", value: (r) => r.locked_delta, align: "end", render: (r) => formatDecimal(r.locked_delta, locale) },
  ];
  return (
    <>
      {ledger.isError ? <ErrorNotice error={ledger.error} /> : null}
      <DataTable caption={t("futures.transactions")} columns={columns} rows={ledger.data ?? []} rowKey={(r) => String(r.entry_id)} empty={t("futures.noTransactions")} />
    </>
  );
}
