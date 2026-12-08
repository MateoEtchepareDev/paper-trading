/* The sweeps, newest first (GET /api/sweeps): each with its status, grid size, attempts and time. */
import { Link } from "react-router";
import { useTranslation } from "react-i18next";

import { useSweeps, type SweepBrief } from "../api/sweeps";
import { DataTable, type Column } from "../components/DataTable";
import { ErrorNotice } from "../components/ErrorNotice";
import { formatDateTime } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";

export function SweepsPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const list = useSweeps();

  const columns: Column<SweepBrief>[] = [
    {
      key: "id",
      label: String(t("sweeps.list.id")),
      sort: "text",
      value: (row) => row.sweep_id,
      render: (row) => <Link to={`/sweeps/${encodeURIComponent(row.sweep_id)}`}>{row.sweep_id}</Link>,
    },
    {
      key: "status",
      label: String(t("sweeps.facts.status")),
      sort: "text",
      value: (row) => row.status,
      render: (row) => String(t(`sweeps.status.${row.status}`)),
    },
    {
      key: "strategy",
      label: String(t("sweeps.facts.strategy")),
      sort: "text",
      value: (row) => row.strategy ?? "",
      render: (row) => (row.strategy ? `${row.strategy}@${row.strategy_version ?? 1}` : String(t("research.missing"))),
    },
    {
      key: "market",
      label: String(t("sweeps.facts.market")),
      sort: "text",
      value: (row) => `${row.symbol} ${row.timeframe}`,
      render: (row) => `${row.symbol} · ${row.timeframe}`,
    },
    {
      key: "combinations",
      label: String(t("sweeps.list.combinations")),
      sort: "decimal",
      value: (row) => String(row.combinations),
      align: "end",
      render: (row) => String(row.combinations),
    },
    {
      key: "attempts",
      label: String(t("sweeps.facts.attempts")),
      sort: "decimal",
      value: (row) => String(row.attempts),
      align: "end",
      render: (row) => String(row.attempts),
    },
    {
      key: "created",
      label: String(t("sweeps.list.created")),
      sort: "decimal",
      value: (row) => String(row.created),
      render: (row) => formatDateTime(row.created, locale),
    },
  ];

  return (
    <section aria-labelledby="page-title">
      <p>
        <Link to="/runs">{String(t("sweeps.list.back"))}</Link>
      </p>
      <h1 id="page-title">{String(t("sweeps.list.title"))}</h1>
      {list.isError ? <ErrorNotice error={list.error} /> : null}
      <DataTable
        caption={String(t("sweeps.list.caption"))}
        columns={columns}
        rows={list.data?.sweeps ?? []}
        rowKey={(row) => row.sweep_id}
        empty={list.isPending ? String(t("research.loading")) : String(t("sweeps.list.empty"))}
      />
    </section>
  );
}
