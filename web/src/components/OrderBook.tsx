import { useTranslation } from "react-i18next";

import type { Market } from "../api/types";
import { useLanguage } from "../i18n/useLanguage";
import { compare, formatDecimal, subtract } from "../money/decimal";

export const BOOK_LEVELS = 20;

type Level = [string, string];
const ASK = "ask";
const BID = "bid";

function sideOf(levels: string[][], direction: 1 | -1): Level[] {
  return levels
    .map(([price = "0", quantity = "0"]): Level => [price, quantity])
    .sort((a, b) => direction * compare(a[0], b[0]))
    .slice(0, BOOK_LEVELS);
}

/* 20 levels a side, asks above the spread (highest first) and bids below it. A click on a price
   fills the order form's price. */
export function OrderBook({ market, onPick }: { market: Market; onPick: (price: string) => void }) {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const asks = sideOf(market.asks, 1);
  const bids = sideOf(market.bids, -1);
  const shownAsks = [...asks].reverse();
  const spread =
    asks[0] !== undefined && bids[0] !== undefined ? subtract(asks[0][0], bids[0][0]) : null;

  function row(level: Level, kind: typeof ASK | typeof BID) {
    const [price, quantity] = level;
    return (
      <li key={`${kind}-${price}`}>
        <button
          type="button"
          className={`book-row ${kind}`}
          onClick={() => onPick(price)}
        >
          <span className="num">{formatDecimal(price, locale)}</span>
          <span className="num">{formatDecimal(quantity, locale)}</span>
        </button>
      </li>
    );
  }

  return (
    <section className="book" aria-labelledby="book-title">
      <h2 id="book-title" className="panel-title">
        {t("book.title")}
      </h2>
      <div className="book-head" aria-hidden="true">
        <span>{t("book.price")}</span>
        <span>{t("book.quantity")}</span>
      </div>
      <ul className="book-list" aria-label={t("book.asks")}>
        {shownAsks.map((level) => row(level, ASK))}
      </ul>
      <p className="book-spread" aria-label={t("book.spread")}>
        {spread === null ? t("book.noSpread") : `${t("book.spread")}: ${formatDecimal(spread, locale)}`}
      </p>
      <ul className="book-list" aria-label={t("book.bids")}>
        {bids.map((level) => row(level, BID))}
      </ul>
    </section>
  );
}
