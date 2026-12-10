/* One USDⓈ-M futures market (F25) in Binance's layout: the header with the mark price, funding
   rate and countdown; the chart with the liquidation price of each open position and the mark
   price; the futures order book; the account, the leverage and mode controls and the order form;
   and the tables of positions, orders, history, funding and transactions. The chart's candles and
   the rules are the symbol's spot ones; the book, mark and funding are the futures market's. */
import { useMemo, useState } from "react";
import { useParams } from "react-router";
import { useTranslation } from "react-i18next";

import {
  useFuturesLive,
  useFuturesMark,
  useFuturesMarket,
  useFuturesOrders,
  useFuturesPositions,
} from "../api/futures";
import { ApiError } from "../api/client";
import { useMarket, useTickers, useWallet } from "../api/trading";
import type { Fill } from "../api/types";
import type { ChartLevel } from "../components/CandleChart";
import { CandleChart } from "../components/CandleChart";
import { ErrorNotice } from "../components/ErrorNotice";
import { FuturesAccount } from "../components/FuturesAccount";
import { FuturesMarkStats } from "../components/FuturesMarkStats";
import { FuturesModes } from "../components/FuturesModes";
import { FuturesOrderForm } from "../components/FuturesOrderForm";
import { FuturesPanel } from "../components/FuturesPanel";
import { OrderBook } from "../components/OrderBook";
import { TickerHeader } from "../components/TickerHeader";
import { quoteOf } from "../trading/prefs";

const DEFAULT_SYMBOL = "BTCUSDT";
const NO_FILLS: Fill[] = [];

export function FuturesPage() {
  const { t } = useTranslation();
  const params = useParams();
  const symbol = (params.symbol ?? DEFAULT_SYMBOL).toUpperCase();
  const market = useMarket(symbol);
  const book = useFuturesMarket(symbol);
  const tickers = useTickers(quoteOf(symbol) || "USDT", "");
  const live = useFuturesLive(symbol);
  const mark = useFuturesMark(symbol);
  const positions = useFuturesPositions(null);
  const open = useFuturesOrders("open", symbol);
  const wallet = useWallet("futures");
  const [picked, setPicked] = useState<{ price: string; seq: number } | null>(null);
  const markPrice = mark.data?.mark ?? null;
  const levels = useMemo<ChartLevel[]>(
    () => [
      ...(positions.data ?? []).flatMap((position) =>
        position.symbol === symbol && position.liquidation_price !== null
          ? [
              {
                price: Number(position.liquidation_price),
                title: t("futures.liquidationLine", { side: position.side === "SHORT" ? t("futures.short") : t("futures.long") }),
                tone: "down" as const,
              },
            ]
          : [],
      ),
      ...(markPrice ? [{ price: Number(markPrice), title: t("futures.markLine"), tone: "neutral" as const }] : []),
    ],
    [positions.data, symbol, markPrice, t],
  );

  if (market.isError) {
    const missing = market.error instanceof ApiError && market.error.code === "unknown_symbol";
    return (
      <section aria-labelledby="page-title">
        <h1 id="page-title">{t("futures.title")}</h1>
        {missing ? <p className="notice" role="alert">{t("spot.unknown", { symbol })}</p> : <ErrorNotice error={market.error} />}
      </section>
    );
  }
  if (market.data === undefined) {
    return (
      <section aria-labelledby="page-title">
        <h1 id="page-title">{t("futures.title")}</h1>
        <p className="hint">{t("common.loading")}</p>
      </section>
    );
  }

  const ticker = tickers.data?.find((row) => row.symbol === symbol);
  const hedge = live.data?.position_mode === "HEDGE";

  return (
    <div className="futures">
      <TickerHeader
        symbol={symbol}
        market={market.data}
        ticker={ticker}
        heading={t("futures.title")}
        extra={<FuturesMarkStats mark={mark.data} />}
      />
      <div className="futures-grid">
        <CandleChart symbol={symbol} fills={NO_FILLS} openOrders={open.data ?? []} levels={levels} />
        {book.data !== undefined ? (
          <OrderBook market={book.data} onPick={(price) => setPicked({ price, seq: (picked?.seq ?? 0) + 1 })} />
        ) : null}
        <div className="futures-side">
          {live.isError ? <ErrorNotice error={live.error} /> : null}
          <FuturesAccount />
          {live.data !== undefined ? <FuturesModes symbol={symbol} live={live.data} /> : null}
          <FuturesOrderForm
            symbol={symbol}
            market={market.data}
            balances={wallet.data ?? []}
            leverage={live.data?.leverage ?? 1}
            hedge={hedge}
            picked={picked}
          />
        </div>
      </div>
      {positions.isError ? <ErrorNotice error={positions.error} /> : null}
      <FuturesPanel symbol={symbol} positions={positions.data ?? []} hedge={hedge} />
    </div>
  );
}
