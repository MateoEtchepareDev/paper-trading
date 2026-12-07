/* Saved strategies: each name with its latest version and how many versions it has. */
import { Link } from "react-router";
import { useTranslation } from "react-i18next";

import { useStrategies, type StrategySummary } from "../api/research";
import { DataTable, type Column } from "../components/DataTable";
import { ErrorNotice } from "../components/ErrorNotice";
import { useLanguage } from "../i18n/useLanguage";
import { formatDateTime } from "../format/format";

export function StrategiesPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const list = useStrategies();

  const columns: Column<StrategySummary>[] = [
    {
      key: "name",
      label: t("research.strategies.name"),
      sort: "text",
      value: (row) => row.name,
      render: (row) => (
        <Link to={`/strategies/${encodeURIComponent(row.name)}/${row.latest}`}>{row.name}</Link>
      ),
    },
    {
      key: "latest",
      label: t("research.strategies.latest"),
      sort: "decimal",
      value: (row) => String(row.latest),
      align: "end",
      render: (row) => `v${row.latest}`,
    },
    {
      key: "versions",
      label: t("research.strategies.versions"),
      sort: "decimal",
      value: (row) => String(row.versions),
      align: "end",
      render: (row) => String(row.versions),
    },
    {
      key: "saved",
      label: t("research.strategies.lastSaved"),
      sort: "decimal",
      value: (row) => String(row.last_saved),
      render: (row) => formatDateTime(row.last_saved, locale),
    },
  ];

  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{t("nav.strategies")}</h1>
      {list.isError ? <ErrorNotice error={list.error} /> : null}
      <DataTable
        caption={t("research.strategies.table")}
        columns={columns}
        rows={list.data ?? []}
        rowKey={(row) => row.name}
        empty={list.isPending ? t("research.loading") : t("research.strategies.empty")}
      />
    </section>
  );
}
