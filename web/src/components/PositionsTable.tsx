import { useTranslation } from "react-i18next";

import { usePositions } from "../api/trading";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal } from "../money/decimal";
import { DataTable, type Column } from "./DataTable";
import { ErrorNotice } from "./ErrorNotice";
import type { Position } from "../api/types";

/* Spot holdings with the average cost, the last price, the value and the profit and loss. */
export function PositionsTable() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const positions = usePositions();
  const fmt = (value: string | null) => (value === null ? t("common.dash") : formatDecimal(value, locale));
  const columns: Column<Position>[] = [
    { key: "asset", label: t("positions.asset"), sort: "text", value: (p) => p.asset, render: (p) => p.asset },
    { key: "quantity", label: t("positions.quantity"), sort: "decimal", value: (p) => p.quantity, align: "end", render: (p) => fmt(p.quantity) },
    { key: "avg", label: t("positions.avgCost"), sort: "decimal", value: (p) => p.avg_cost ?? "0", align: "end", render: (p) => fmt(p.avg_cost) },
    { key: "last", label: t("positions.last"), sort: "decimal", value: (p) => p.last_price ?? "0", align: "end", render: (p) => fmt(p.last_price) },
    { key: "value", label: t("positions.value"), sort: "decimal", value: (p) => p.value_usdt ?? "0", align: "end", render: (p) => fmt(p.value_usdt) },
    { key: "unrealized", label: t("positions.unrealized"), sort: "decimal", value: (p) => p.unrealized_usdt ?? "0", align: "end", render: (p) => fmt(p.unrealized_usdt) },
    { key: "realized", label: t("positions.realized"), sort: "decimal", value: (p) => p.realized_usdt, align: "end", render: (p) => fmt(p.realized_usdt) },
  ];
  return (
    <section aria-labelledby="positions-title">
      <h2 id="positions-title" className="panel-title">
        {t("positions.title")}
      </h2>
      {positions.isError ? <ErrorNotice error={positions.error} /> : null}
      <DataTable caption={t("positions.title")} columns={columns} rows={positions.data ?? []} rowKey={(p) => p.asset} empty={t("positions.empty")} />
    </section>
  );
}
