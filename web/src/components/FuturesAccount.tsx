/* The futures account (F25): the wallet balance, what is free and what margin holds, the
   unrealised P&L and the margin ratio, from the backend's account view. */
import { useTranslation } from "react-i18next";

import { useFuturesAccount } from "../api/futures";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal, isZero } from "../money/decimal";
import { formatPercent } from "../format/format";
import { ErrorNotice } from "./ErrorNotice";

export function FuturesAccount() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const account = useFuturesAccount();

  if (account.isError) {
    return <ErrorNotice error={account.error} />;
  }
  const data = account.data;
  const money = (value: string | undefined) => (value === undefined ? t("common.dash") : formatDecimal(value, locale));
  const pnl = data?.unrealised_pnl;
  const pnlClass = pnl === undefined || isZero(pnl) ? "" : pnl.startsWith("-") ? "down" : "up";
  const ratio = data === undefined ? t("common.dash") : formatPercent(Number(data.margin_ratio), locale);

  return (
    <section className="futures-account card" aria-labelledby="futures-account-title">
      <h2 id="futures-account-title" className="panel-title">
        {t("futures.account")}
      </h2>
      <dl className="summary">
        <div>
          <dt>{t("futures.walletBalance")}</dt>
          <dd className="num">{money(data?.wallet_balance)}</dd>
        </div>
        <div>
          <dt>{t("futures.available")}</dt>
          <dd className="num">{money(data?.available)}</dd>
        </div>
        <div>
          <dt>{t("futures.marginUsed")}</dt>
          <dd className="num">{money(data?.margin_used)}</dd>
        </div>
        <div>
          <dt>{t("futures.unrealized")}</dt>
          <dd className={`num ${pnlClass}`}>{money(pnl)}</dd>
        </div>
        <div>
          <dt>{t("futures.marginRatio")}</dt>
          <dd className="num">{ratio}</dd>
        </div>
      </dl>
    </section>
  );
}
