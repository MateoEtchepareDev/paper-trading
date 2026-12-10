/* The margin account's open orders and history (F28), with cancel on the open orders. The same
   order rows as the spot and futures tables, read with market "margin". */
import { useTranslation } from "react-i18next";

import { useCancelMarginOrder, useMarginOrders } from "../../api/margin";
import type { Order } from "../../api/types";
import { formatDateTime } from "../../format/format";
import { useLanguage } from "../../i18n/useLanguage";
import { formatDecimal } from "../../money/decimal";
import { DataTable, type Column } from "../DataTable";
import { ErrorNotice } from "../ErrorNotice";

export function MarginOrdersPanel({ symbol }: { symbol: string | null }) {
  const { t } = useTranslation();
  const open = useMarginOrders("open", symbol);
  const history = useMarginOrders("history", symbol);
  const cancel = useCancelMarginOrder();
  return (
    <section className="margin-orders" aria-labelledby="margin-orders-title">
      <h2 id="margin-orders-title" className="panel-title">
        {t("marginPage.orders")}
      </h2>
      {cancel.error ? <ErrorNotice error={cancel.error} /> : null}
      <OrdersTable status="open" rows={open.data} error={open.error} isError={open.isError} onCancel={(id) => cancel.mutate(id)} busy={cancel.isPending} />
      <OrdersTable status="history" rows={history.data} error={history.error} isError={history.isError} />
    </section>
  );
}

function OrdersTable({
  status,
  rows,
  error,
  isError,
  onCancel,
  busy,
}: {
  status: "open" | "history";
  rows: Order[] | undefined;
  error: unknown;
  isError: boolean;
  onCancel?: (id: number) => void;
  busy?: boolean;
}) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const fmt = (value: string | null) => (value === null ? t("common.dash") : formatDecimal(value, locale));
  const columns: Column<Order>[] = [
    { key: "time", label: t("futures.time"), sort: "decimal", value: (o) => String(o.time), render: (o) => formatDateTime(o.time, locale) },
    { key: "symbol", label: t("futures.symbol"), sort: "text", value: (o) => o.symbol, render: (o) => o.symbol },
    { key: "side", label: t("order.side"), sort: "text", value: (o) => o.side, render: (o) => t(`side.${o.side}`) },
    { key: "type", label: t("order.type"), sort: "text", value: (o) => o.type, render: (o) => t(`orderType.${o.type}`, { defaultValue: o.type }) },
    { key: "price", label: t("order.price"), sort: "decimal", value: (o) => o.price ?? "0", align: "end", render: (o) => fmt(o.price) },
    { key: "qty", label: t("order.quantity"), sort: "decimal", value: (o) => o.orig_qty, align: "end", render: (o) => fmt(o.orig_qty) },
    { key: "status", label: t("futures.status"), sort: "text", value: (o) => o.status, render: (o) => t(`status.${o.status}`, { defaultValue: o.status }) },
  ];
  if (onCancel !== undefined) {
    columns.push({
      key: "cancel",
      label: t("futures.action"),
      render: (o) => (
        <button type="button" className="ghost" aria-label={t("marginPage.cancelAria", { id: o.order_id })} disabled={busy} onClick={() => onCancel(o.order_id)}>
          {t("futures.cancel")}
        </button>
      ),
    });
  }
  return (
    <>
      {isError ? <ErrorNotice error={error} /> : null}
      <DataTable
        caption={status === "open" ? t("marginPage.openOrders") : t("marginPage.history")}
        columns={columns}
        rows={rows ?? []}
        rowKey={(o) => String(o.order_id)}
        empty={t("marginPage.noOrders")}
      />
    </>
  );
}
