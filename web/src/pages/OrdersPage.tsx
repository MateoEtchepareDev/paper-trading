import { useTranslation } from "react-i18next";

import { OrdersTabs } from "../components/OrdersTabs";

/* Every order, fill and ledger row, across markets. */
export function OrdersPage() {
  const { t } = useTranslation();
  return (
    <div>
      <h1 id="page-title">{t("nav.orders")}</h1>
      <OrdersTabs scope={null} withTransactions withSymbolFilter label={t("nav.orders")} />
    </div>
  );
}
