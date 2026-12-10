import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";

import type { Market, Ticker } from "../api/types";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal, isZero } from "../money/decimal";
import { baseOf, quoteOf } from "../trading/prefs";

/* The symbol, the last price and the 24-hour statistics. */
export function TickerHeader({
  symbol,
  market,
  ticker,
  heading,
  extra,
}: {
  symbol: string;
  market: Market | undefined;
  ticker: Ticker | undefined;
  heading?: string;
  extra?: ReactNode;
}) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const quote = quoteOf(symbol);
  const change = ticker?.change_pct ?? null;
  const rising = change !== null && !change.startsWith("-") && !isZero(change);
  const falling = change !== null && change.startsWith("-");
  return (
    <header className="ticker-header">
      <h1 className="sr-only">{heading ?? t("nav.spot")}</h1>
      <h2 className="pair">
        {baseOf(symbol)}/{quote}
      </h2>
      <p className={`last-price ${rising ? "up" : falling ? "down" : ""}`}>
        {market?.last_price ? formatDecimal(market.last_price, locale) : t("common.dash")}
      </p>
      <dl className="stats">
        <div>
          <dt>{t("ticker.change")}</dt>
          <dd className={rising ? "up" : falling ? "down" : ""}>
            {change === null
              ? t("common.dash")
              : t("format.percent", { value: formatDecimal(change, locale, 2) })}
          </dd>
        </div>
        <div>
          <dt>{t("ticker.high")}</dt>
          <dd className="num">{ticker?.high ? formatDecimal(ticker.high, locale) : t("common.dash")}</dd>
        </div>
        <div>
          <dt>{t("ticker.low")}</dt>
          <dd className="num">{ticker?.low ? formatDecimal(ticker.low, locale) : t("common.dash")}</dd>
        </div>
        <div>
          <dt>{t("ticker.volume", { quote })}</dt>
          <dd className="num">
            {ticker?.quote_volume ? formatDecimal(ticker.quote_volume, locale, 2) : t("common.dash")}
          </dd>
        </div>
      </dl>
      {extra}
    </header>
  );
}
