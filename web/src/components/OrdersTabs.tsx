/* Open orders, order history and trade history. Each tab can be filtered and exports the rows on
   screen as CSV. Cancel and cancel all act on this tab's symbol scope. The transaction history
   (the ledger) is LedgerPanel. */
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";

import { useCancelAll, useCancelOrder, useFills, useOrders } from "../api/trading";
import type { Fill, Order } from "../api/types";
import { formatDateTime } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal } from "../money/decimal";
import { downloadCsv, toCsv, type CsvCell } from "../trading/csv";
import { DataTable, type Column } from "./DataTable";
import { ErrorNotice } from "./ErrorNotice";
import { LedgerPanel } from "./LedgerPanel";
import { Tabs } from "./Tabs";

type TabId = "open" | "history" | "trades" | "transactions";
const DAY_MS = 86_400_000;
const ORDER_TYPES = [
  "MARKET",
  "LIMIT",
  "LIMIT_MAKER",
  "STOP_LOSS",
  "STOP_LOSS_LIMIT",
  "TAKE_PROFIT",
  "TAKE_PROFIT_LIMIT",
] as const;
const STATUSES = ["NEW", "PARTIALLY_FILLED", "FILLED", "CANCELED", "EXPIRED", "REJECTED"] as const;
const OCO_CHILD = "↳";

/* Trailing deltas are basis points (1 bip = 0.01 %). The percent is written from the integer,
   without floats. */
function bipsToPercent(bips: number): string {
  return `${Math.floor(bips / 100)}.${String(bips % 100).padStart(2, "0")}`;
}

/* The legs of one OCO list sit together, where the list first appears. */
function groupOco(orders: readonly Order[]): Order[] {
  const legs = new Map<number, Order[]>();
  for (const order of orders) {
    if (order.order_list_id >= 0) {
      legs.set(order.order_list_id, [...(legs.get(order.order_list_id) ?? []), order]);
    }
  }
  const placed = new Set<number>();
  const out: Order[] = [];
  for (const order of orders) {
    if (order.order_list_id < 0) {
      out.push(order);
    } else if (!placed.has(order.order_list_id)) {
      placed.add(order.order_list_id);
      out.push(...(legs.get(order.order_list_id) ?? []));
    }
  }
  return out;
}

interface Filters {
  symbol: string;
  side: string;
  type: string;
  status: string;
  from: string;
  to: string;
}

const NO_FILTERS: Filters = { symbol: "", side: "", type: "", status: "", from: "", to: "" };

interface Col<R> extends Column<R> {
  csv: (row: R) => CsvCell;
}

function inDates(time: number, filters: Filters): boolean {
  const from = filters.from === "" ? Number.NEGATIVE_INFINITY : Date.parse(filters.from);
  const to = filters.to === "" ? Number.POSITIVE_INFINITY : Date.parse(filters.to) + DAY_MS;
  return time >= from && time < to;
}

function matchesOrder(order: Order, filters: Filters): boolean {
  return (
    (filters.symbol === "" || order.symbol.includes(filters.symbol.toUpperCase())) &&
    (filters.side === "" || order.side === filters.side) &&
    (filters.type === "" || order.type === filters.type) &&
    (filters.status === "" || order.status === filters.status) &&
    inDates(order.time, filters)
  );
}

export function OrdersTabs({
  scope,
  withTransactions,
  withSymbolFilter,
  label,
}: {
  scope: string | null;
  withTransactions: boolean;
  withSymbolFilter: boolean;
  label: string;
}) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const panelId = useId();
  const [tab, setTab] = useState<TabId>("open");
  const [filters, setFilters] = useState<Filters>(NO_FILTERS);
  const [notice, setNotice] = useState<unknown>(null);
  const open = useOrders("open", scope);
  const history = useOrders("history", scope);
  const fills = useFills(scope);
  const cancel = useCancelOrder();
  const cancelAll = useCancelAll(scope);

  const tabs: { id: TabId; label: string }[] = [
    { id: "open", label: t("orders.open") },
    { id: "history", label: t("orders.history") },
    { id: "trades", label: t("orders.trades") },
    ...(withTransactions ? [{ id: "transactions" as const, label: t("orders.transactions") }] : []),
  ];

  function update<K extends keyof Filters>(key: K, value: Filters[K]) {
    setFilters((current) => ({ ...current, [key]: value }));
  }

  function fmt(value: string | null | undefined): string {
    return value === null || value === undefined ? t("common.dash") : formatDecimal(value, locale);
  }

  const orderColumns: Col<Order>[] = [
    {
      key: "time",
      label: t("orders.time"),
      sort: "decimal",
      value: (o) => String(o.time),
      render: (o) => formatDateTime(o.time, locale),
      csv: (o) => new Date(o.time).toISOString(),
    },
    { key: "symbol", label: t("orders.symbol"), sort: "text", value: (o) => o.symbol, render: (o) => o.symbol, csv: (o) => o.symbol },
    { key: "side", label: t("orders.side"), sort: "text", value: (o) => o.side, render: (o) => t(`side.${o.side}`), csv: (o) => o.side },
    {
      key: "type",
      label: t("orders.type"),
      sort: "text",
      value: (o) => o.type,
      render: (o) => t(`orderType.${o.type}`, { defaultValue: o.type }),
      csv: (o) => o.type,
    },
    {
      key: "list",
      label: t("orders.oco"),
      sort: "decimal",
      value: (o) => String(o.order_list_id),
      render: (o) =>
        o.order_list_id < 0 ? (
          t("common.dash")
        ) : (
          <span className={firstLeg.get(o.order_list_id) === o.order_id ? undefined : "oco-leg"}>
            {firstLeg.get(o.order_list_id) === o.order_id ? "" : `${OCO_CHILD} `}#{o.order_list_id}
          </span>
        ),
      csv: (o) => (o.order_list_id < 0 ? "" : String(o.order_list_id)),
    },
    { key: "price", label: t("orders.price"), sort: "decimal", value: (o) => o.price ?? "0", align: "end", render: (o) => fmt(o.price), csv: (o) => o.price ?? "" },
    { key: "stop", label: t("orders.stopOrActivation"), sort: "decimal", value: (o) => o.stop_price ?? "0", align: "end", render: (o) => fmt(o.stop_price), csv: (o) => o.stop_price ?? "" },
    {
      key: "trailing",
      label: t("orders.trailing"),
      sort: "decimal",
      value: (o) => String(o.trailing_delta ?? 0),
      align: "end",
      render: (o) => (o.trailing_delta === null ? t("common.dash") : `${bipsToPercent(o.trailing_delta)} %`),
      csv: (o) => (o.trailing_delta === null ? "" : bipsToPercent(o.trailing_delta)),
    },
    { key: "quantity", label: t("orders.quantity"), sort: "decimal", value: (o) => o.orig_qty, align: "end", render: (o) => fmt(o.orig_qty), csv: (o) => o.orig_qty },
    { key: "filled", label: t("orders.filled"), sort: "decimal", value: (o) => o.executed_qty, align: "end", render: (o) => fmt(o.executed_qty), csv: (o) => o.executed_qty },
    { key: "total", label: t("orders.total"), sort: "decimal", value: (o) => o.cummulative_quote_qty, align: "end", render: (o) => fmt(o.cummulative_quote_qty), csv: (o) => o.cummulative_quote_qty },
    {
      key: "status",
      label: t("orders.status"),
      sort: "text",
      value: (o) => o.status,
      render: (o) => t(`status.${o.status}`, { defaultValue: o.status }),
      csv: (o) => o.status,
    },
    {
      key: "action",
      label: t("orders.action"),
      render: (o) =>
        tab === "open" ? (
          <button
            type="button"
            className="ghost small"
            aria-label={t("orders.cancelOne", { id: o.order_id })}
            disabled={cancel.isPending}
            onClick={() => cancel.mutate(o.order_id, { onError: setNotice })}
          >
            {t("orders.cancel")}
          </button>
        ) : null,
      csv: () => "",
    },
  ];

  const fillColumns: Col<Fill>[] = [
    {
      key: "time",
      label: t("orders.time"),
      sort: "decimal",
      value: (f) => String(f.time),
      render: (f) => formatDateTime(f.time, locale),
      csv: (f) => new Date(f.time).toISOString(),
    },
    { key: "symbol", label: t("orders.symbol"), sort: "text", value: (f) => f.symbol, render: (f) => f.symbol, csv: (f) => f.symbol },
    { key: "side", label: t("orders.side"), sort: "text", value: (f) => f.side, render: (f) => t(`side.${f.side}`), csv: (f) => f.side },
    { key: "price", label: t("orders.price"), sort: "decimal", value: (f) => f.price, align: "end", render: (f) => fmt(f.price), csv: (f) => f.price },
    { key: "qty", label: t("orders.quantity"), sort: "decimal", value: (f) => f.qty, align: "end", render: (f) => fmt(f.qty), csv: (f) => f.qty },
    { key: "quote", label: t("orders.total"), sort: "decimal", value: (f) => f.quote_qty, align: "end", render: (f) => fmt(f.quote_qty), csv: (f) => f.quote_qty },
    {
      key: "fee",
      label: t("orders.fee"),
      sort: "decimal",
      value: (f) => f.commission,
      align: "end",
      render: (f) => `${fmt(f.commission)} ${f.commission_asset}`,
      csv: (f) => `${f.commission} ${f.commission_asset}`,
    },
    {
      key: "role",
      label: t("orders.role"),
      sort: "text",
      value: (f) => (f.is_maker ? "maker" : "taker"),
      render: (f) => t(f.is_maker ? "orders.maker" : "orders.taker"),
      csv: (f) => (f.is_maker ? "maker" : "taker"),
    },
  ];

  const orderRows = groupOco((tab === "open" ? open.data : history.data) ?? []);
  const firstLeg = new Map<number, number>();
  for (const order of orderRows) {
    if (order.order_list_id >= 0 && !firstLeg.has(order.order_list_id)) {
      firstLeg.set(order.order_list_id, order.order_id);
    }
  }
  const visibleOrders = orderRows.filter((order) => matchesOrder(order, filters));
  const visibleFills = (fills.data ?? []).filter(
    (fill) =>
      (filters.symbol === "" || fill.symbol.includes(filters.symbol.toUpperCase())) &&
      (filters.side === "" || fill.side === filters.side) &&
      inDates(fill.time, filters),
  );

  function exportCsv() {
    const stamp = new Date().toISOString().slice(0, 10);
    if (tab === "trades") {
      downloadCsv(
        `trades-${stamp}.csv`,
        toCsv(fillColumns.map((c) => c.label), visibleFills.map((r) => fillColumns.map((c) => c.csv(r)))),
      );
      return;
    }
    downloadCsv(
      `${tab}-orders-${stamp}.csv`,
      toCsv(orderColumns.map((c) => c.label), visibleOrders.map((r) => orderColumns.map((c) => c.csv(r)))),
    );
  }

  const failure: unknown = [open, history, fills].find((q) => q.isError)?.error ?? notice;
  const exportable = tab === "trades" ? visibleFills.length : visibleOrders.length;
  const showFilters = tab !== "transactions";

  return (
    <section className="orders" aria-label={label}>
      <Tabs label={label} items={tabs} value={tab} onChange={setTab} panelId={panelId} />
      <div id={panelId} role="tabpanel">
        {showFilters ? (
          <form className="filters" role="search" aria-label={t("orders.filters")} onSubmit={(e) => e.preventDefault()}>
            {withSymbolFilter ? (
              <label className="field-inline">
                <span>{t("orders.symbol")}</span>
                <input value={filters.symbol} onChange={(e) => update("symbol", e.target.value)} />
              </label>
            ) : null}
            <label className="field-inline">
              <span>{t("orders.side")}</span>
              <select value={filters.side} onChange={(e) => update("side", e.target.value)}>
                <option value="">{t("orders.any")}</option>
                <option value="BUY">{t("side.BUY")}</option>
                <option value="SELL">{t("side.SELL")}</option>
              </select>
            </label>
            {tab === "open" || tab === "history" ? (
              <>
                <label className="field-inline">
                  <span>{t("orders.type")}</span>
                  <select value={filters.type} onChange={(e) => update("type", e.target.value)}>
                    <option value="">{t("orders.any")}</option>
                    {ORDER_TYPES.map((type) => (
                      <option key={type} value={type}>{t(`orderType.${type}`)}</option>
                    ))}
                  </select>
                </label>
                <label className="field-inline">
                  <span>{t("orders.status")}</span>
                  <select value={filters.status} onChange={(e) => update("status", e.target.value)}>
                    <option value="">{t("orders.any")}</option>
                    {STATUSES.map((status) => (
                      <option key={status} value={status}>{t(`status.${status}`)}</option>
                    ))}
                  </select>
                </label>
              </>
            ) : null}
            <label className="field-inline">
              <span>{t("orders.from")}</span>
              <input type="date" value={filters.from} onChange={(e) => update("from", e.target.value)} />
            </label>
            <label className="field-inline">
              <span>{t("orders.to")}</span>
              <input type="date" value={filters.to} onChange={(e) => update("to", e.target.value)} />
            </label>
            <button type="button" className="ghost" onClick={() => setFilters(NO_FILTERS)}>
              {t("orders.clear")}
            </button>
            <button type="button" className="ghost" onClick={exportCsv} disabled={exportable === 0}>
              {t("orders.csv")}
            </button>
            {tab === "open" && orderRows.length > 0 ? (
              <button
                type="button"
                className="ghost danger"
                disabled={cancelAll.isPending}
                onClick={() => cancelAll.mutate(undefined, { onError: setNotice })}
              >
                {t("orders.cancelAll")}
              </button>
            ) : null}
          </form>
        ) : null}
        {failure !== null && failure !== undefined ? <ErrorNotice error={failure} /> : null}
        {tab === "trades" ? (
          <DataTable caption={t("orders.trades")} columns={fillColumns} rows={visibleFills} rowKey={(f) => String(f.trade_id)} empty={t("orders.empty")} />
        ) : tab === "transactions" ? (
          <LedgerPanel />
        ) : (
          <DataTable
            caption={t(tab === "open" ? "orders.open" : "orders.history")}
            columns={orderColumns}
            rows={visibleOrders}
            rowKey={(o) => String(o.order_id)}
            empty={t("orders.empty")}
          />
        )}
      </div>
    </section>
  );
}
