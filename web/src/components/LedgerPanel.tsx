/* The ledger: every balance change (fees, transfers, reservations, fills, top-ups and resets),
   newest first, filtered by asset and kind, paged by offset, and exported as CSV. The same rows
   show on the Orders and Wallet pages. */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useLedger } from "../api/trading";
import type { LedgerRow } from "../api/types";
import { formatDateTime } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal } from "../money/decimal";
import { downloadCsv, toCsv, type CsvCell } from "../trading/csv";
import { DataTable, type Column } from "./DataTable";
import { ErrorNotice } from "./ErrorNotice";

export const LEDGER_PAGE = 50;

interface LedgerColumn extends Column<LedgerRow> {
  csv: (row: LedgerRow) => CsvCell;
}

export function LedgerPanel() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const [asset, setAsset] = useState("");
  const [kind, setKind] = useState("");
  const [offset, setOffset] = useState(0);
  const ledger = useLedger(null, offset, LEDGER_PAGE);
  const rows = (ledger.data ?? []).filter(
    (row) =>
      (asset === "" || row.asset.includes(asset.trim().toUpperCase())) &&
      (kind === "" || row.kind.includes(kind.trim().toLowerCase())),
  );

  const fmt = (value: string) => formatDecimal(value, locale);
  const columns: LedgerColumn[] = [
    {
      key: "time",
      label: t("ledger.time"),
      sort: "decimal",
      value: (r) => String(r.time),
      render: (r) => formatDateTime(r.time, locale),
      csv: (r) => new Date(r.time).toISOString(),
    },
    {
      key: "wallet",
      label: t("ledger.wallet"),
      sort: "text",
      value: (r) => r.wallet,
      render: (r) => t(`wallet.${r.wallet}`, { defaultValue: r.wallet }),
      csv: (r) => r.wallet,
    },
    {
      key: "kind",
      label: t("ledger.kind"),
      sort: "text",
      value: (r) => r.kind,
      render: (r) => t(`ledger.${r.kind}`, { defaultValue: r.kind }),
      csv: (r) => r.kind,
    },
    { key: "asset", label: t("ledger.asset"), sort: "text", value: (r) => r.asset, render: (r) => r.asset, csv: (r) => r.asset },
    {
      key: "free",
      label: t("ledger.free"),
      sort: "decimal",
      value: (r) => r.free_delta,
      align: "end",
      render: (r) => fmt(r.free_delta),
      csv: (r) => r.free_delta,
    },
    {
      key: "locked",
      label: t("ledger.locked"),
      sort: "decimal",
      value: (r) => r.locked_delta,
      align: "end",
      render: (r) => fmt(r.locked_delta),
      csv: (r) => r.locked_delta,
    },
    {
      key: "note",
      label: t("ledger.note"),
      render: (r) => r.note ?? t("common.dash"),
      csv: (r) => r.note ?? "",
    },
  ];

  function exportCsv() {
    const stamp = new Date().toISOString().slice(0, 10);
    downloadCsv(
      `ledger-${stamp}.csv`,
      toCsv(columns.map((c) => c.label), rows.map((r) => columns.map((c) => c.csv(r)))),
    );
  }

  return (
    <section aria-labelledby="ledger-title" className="ledger">
      <h2 id="ledger-title" className="panel-title">
        {t("ledger.title")}
      </h2>
      <form className="filters" role="search" aria-label={t("ledger.filters")} onSubmit={(e) => e.preventDefault()}>
        <label className="field-inline">
          <span>{t("ledger.asset")}</span>
          <input value={asset} onChange={(e) => setAsset(e.target.value)} />
        </label>
        <label className="field-inline">
          <span>{t("ledger.kind")}</span>
          <input value={kind} onChange={(e) => setKind(e.target.value)} />
        </label>
        <button type="button" className="ghost" onClick={exportCsv} disabled={rows.length === 0}>
          {t("orders.csv")}
        </button>
      </form>
      {ledger.isError ? <ErrorNotice error={ledger.error} /> : null}
      <DataTable
        caption={t("ledger.title")}
        columns={columns}
        rows={rows}
        rowKey={(r) => String(r.entry_id)}
        empty={t("orders.empty")}
      />
      <nav className="pager" aria-label={t("orders.paging")}>
        <button type="button" className="ghost" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - LEDGER_PAGE))}>
          {t("orders.previous")}
        </button>
        <span className="hint">{t("orders.page", { page: Math.floor(offset / LEDGER_PAGE) + 1 })}</span>
        <button
          type="button"
          className="ghost"
          disabled={(ledger.data ?? []).length < LEDGER_PAGE}
          onClick={() => setOffset(offset + LEDGER_PAGE)}
        >
          {t("orders.next")}
        </button>
      </nav>
    </section>
  );
}
