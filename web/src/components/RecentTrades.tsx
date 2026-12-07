import { useTranslation } from "react-i18next";

import { useTrades } from "../api/trading";
import { formatDateTime } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal } from "../money/decimal";

/* The latest public trades. A buyer-driven trade is green, a seller-driven one red. */
export function RecentTrades({ symbol }: { symbol: string }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const trades = useTrades(symbol);
  return (
    <section className="trades" aria-labelledby="trades-title">
      <h2 id="trades-title" className="panel-title">
        {t("trades.title")}
      </h2>
      {trades.isError ? <p className="notice" role="alert">{t("trades.unavailable")}</p> : null}
      <ul className="trade-list">
        {(trades.data ?? []).map((trade) => {
          const buyer = trade.taker_side === "BUY";
          return (
            <li key={`${trade.trade_id ?? ""}-${trade.time}-${trade.price}`} className={buyer ? "buy" : "sell"}>
              <span className="num">{formatDecimal(trade.price, locale)}</span>
              <span className="num">{formatDecimal(trade.qty, locale)}</span>
              <time dateTime={new Date(trade.time).toISOString()}>
                {formatDateTime(trade.time, locale)}
              </time>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
