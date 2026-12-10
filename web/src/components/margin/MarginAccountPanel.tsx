/* The margin account in Binance's terms: the margin level with its tone, the margin-call and
   liquidation levels, the interest, the debt, the bad debt, the maximum borrowable per asset, and
   each held asset's margin-call and liquidation prices. The margin-call and liquidation banners
   sit above it. The approximate values carry a badge (the rules file's defaults). */
import { useTranslation } from "react-i18next";

import type { MarginOpen } from "../../api/margin";
import { bannerFor, isApproximate, levelTone, statusKey } from "../../margin/rules";
import { useLanguage } from "../../i18n/useLanguage";
import { formatDecimal } from "../../money/decimal";
import { DataTable, type Column } from "../DataTable";

interface AssetRow {
  asset: string;
  collateral: string;
  principal: string;
  interest: string;
  maxBorrow: string | null;
}

function Approximate() {
  const { t } = useTranslation();
  return <span className="badge approximate">{t("marginPage.approximate")}</span>;
}

export function MarginBanner({ account }: { account: MarginOpen }) {
  const { t } = useTranslation();
  const banner = bannerFor(account.status);
  if (banner === null) {
    return null;
  }
  return (
    <div className={`notice margin-banner ${banner}`} role="alert" data-banner={banner}>
      <p>{t(`marginPage.banner.${banner}`)}</p>
      <p className="hint">{t(`marginPage.bannerHint.${banner}`)}</p>
    </div>
  );
}

export function MarginAccountPanel({ account }: { account: MarginOpen }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const fmt = (value: string | null) => (value === null ? t("common.dash") : formatDecimal(value, locale));
  const tone = levelTone(account.level, account.margin_call_level, account.liquidation_level);
  const limits = isApproximate("level_limits", account.mode);
  const assets = [...new Set([...Object.keys(account.collateral), ...Object.keys(account.loans)])].sort();
  const rows: AssetRow[] = assets.map((asset) => ({
    asset,
    collateral: account.collateral[asset] ?? "0",
    principal: account.loans[asset]?.principal ?? "0",
    interest: account.loans[asset]?.interest ?? "0",
    maxBorrow: account.max_borrowable[asset] ?? null,
  }));
  const columns: Column<AssetRow>[] = [
    { key: "asset", label: t("marginPage.asset"), sort: "text", value: (r) => r.asset, render: (r) => r.asset },
    { key: "collateral", label: t("marginPage.collateral"), sort: "decimal", value: (r) => r.collateral, align: "end", render: (r) => fmt(r.collateral) },
    { key: "principal", label: t("marginPage.borrowed"), sort: "decimal", value: (r) => r.principal, align: "end", render: (r) => fmt(r.principal) },
    { key: "interest", label: t("marginPage.interest"), sort: "decimal", value: (r) => r.interest, align: "end", render: (r) => fmt(r.interest) },
    { key: "max", label: t("marginPage.maxBorrowable"), sort: "decimal", value: (r) => r.maxBorrow ?? "0", align: "end", render: (r) => fmt(r.maxBorrow) },
    {
      key: "call",
      label: t("marginPage.callPrice"),
      sort: "decimal",
      value: (r) => account.trigger_prices[r.asset]?.margin_call ?? "0",
      align: "end",
      render: (r) => fmt(account.trigger_prices[r.asset]?.margin_call ?? null),
    },
    {
      key: "liq",
      label: t("marginPage.liquidationPrice"),
      sort: "decimal",
      value: (r) => account.trigger_prices[r.asset]?.liquidation ?? "0",
      align: "end",
      render: (r) => fmt(account.trigger_prices[r.asset]?.liquidation ?? null),
    },
  ];
  return (
    <section className="margin-account" aria-labelledby="margin-account-title">
      <h2 id="margin-account-title" className="panel-title">
        {t("marginPage.account", { mode: t(`marginPage.mode.${account.mode}`) })}
      </h2>
      <p className={`margin-level ${tone}`} data-testid="margin-level">
        <span>{t("marginPage.level")}</span>{" "}
        <strong>{account.level === null ? t("common.dash") : formatDecimal(account.level, locale, 4)}</strong>{" "}
        <span className="badge">{t(statusKey(account.status))}</span>
      </p>
      <dl className="margin-stats">
        <div>
          <dt>{t("marginPage.callLevel")}</dt>
          <dd>
            {fmt(account.margin_call_level)} {limits ? <Approximate /> : null}
          </dd>
        </div>
        <div>
          <dt>{t("marginPage.liquidationLevel")}</dt>
          <dd>
            {fmt(account.liquidation_level)} {limits ? <Approximate /> : null}
          </dd>
        </div>
        <div>
          <dt>{t("marginPage.hourlyRate")}</dt>
          <dd>
            {formatDecimal(account.hourly_rate, locale, 6)} <Approximate />
          </dd>
        </div>
        <div>
          <dt>{t("marginPage.liquidationFee")}</dt>
          <dd>{formatDecimal(account.liquidation_fee, locale, 4)}</dd>
        </div>
        <div>
          <dt>{t("marginPage.interestCharged")}</dt>
          <dd>{fmt(account.interest_charged)}</dd>
        </div>
        <div>
          <dt>{t("marginPage.minLevel")}</dt>
          <dd>{fmt(account.min_level)}</dd>
        </div>
        <div>
          <dt>{t("marginPage.liquidations")}</dt>
          <dd>{formatDecimal(String(account.liquidations), locale, 0)}</dd>
        </div>
        <div>
          <dt>{t("marginPage.badDebt")}</dt>
          <dd>{fmt(account.bad_debt)}</dd>
        </div>
      </dl>
      <DataTable caption={t("marginPage.assetsCaption")} columns={columns} rows={rows} rowKey={(r) => r.asset} empty={t("marginPage.noAssets")} />
    </section>
  );
}
