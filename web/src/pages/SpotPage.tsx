import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useParams } from "react-router";

import { ApiError } from "../api/client";
import { useFills, useMarket, useOrders, useSettingsData, useTickers, useWallet } from "../api/trading";
import { CandleChart } from "../components/CandleChart";
import { ErrorNotice } from "../components/ErrorNotice";
import { OrderBook } from "../components/OrderBook";
import { OrderForm } from "../components/OrderForm";
import { OrdersTabs } from "../components/OrdersTabs";
import { RecentTrades } from "../components/RecentTrades";
import { TickerHeader } from "../components/TickerHeader";
import { quoteOf } from "../trading/prefs";

export const DEFAULT_SYMBOL = "BTCUSDT";

/* One market: the header and statistics, the chart, the book and trades, the order form, and the
   orders for this symbol. A click in the book fills the form's price. */
export function SpotPage() {
  const { t } = useTranslation();
  const params = useParams();
  const symbol = (params.symbol ?? DEFAULT_SYMBOL).toUpperCase();
  const quote = quoteOf(symbol) || "USDT";
  const market = useMarket(symbol);
  const tickers = useTickers(quote, "");
  const balances = useWallet("spot");
  const settings = useSettingsData();
  const fills = useFills(symbol);
  const open = useOrders("open", symbol);
  const [picked, setPicked] = useState<{ price: string; seq: number } | null>(null);

  const ticker = tickers.data?.find((row) => row.symbol === symbol);

  if (market.isError) {
    const missing = market.error instanceof ApiError && market.error.code === "unknown_symbol";
    return (
      <section aria-labelledby="page-title">
        <h1 id="page-title">{t("spot.title")}</h1>
        {missing ? <p className="notice" role="alert">{t("spot.unknown", { symbol })}</p> : <ErrorNotice error={market.error} />}
      </section>
    );
  }
  if (market.data === undefined) {
    return (
      <section aria-labelledby="page-title">
        <h1 id="page-title">{t("spot.title")}</h1>
        <p className="hint">{t("common.loading")}</p>
      </section>
    );
  }

  return (
    <div className="spot">
      <TickerHeader symbol={symbol} market={market.data} ticker={ticker} />
      <p className="spot-replay">
        <Link to="/replay">{t("replay.link")}</Link>
      </p>
      <div className="spot-grid">
        <CandleChart symbol={symbol} fills={fills.data ?? []} openOrders={open.data ?? []} />
        <OrderBook market={market.data} onPick={(price) => setPicked({ price, seq: (picked?.seq ?? 0) + 1 })} />
        <RecentTrades symbol={symbol} />
        <OrderForm
          symbol={symbol}
          market={market.data}
          balances={balances.data ?? []}
          fees={settings.data?.fees}
          picked={picked}
        />
      </div>
      <OrdersTabs scope={symbol} withTransactions={false} withSymbolFilter={false} label={t("spot.orders")} />
    </div>
  );
}
