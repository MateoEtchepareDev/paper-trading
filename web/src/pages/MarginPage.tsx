/* The margin page (F28) in Binance's layout: the cross account or an isolated pair, its margin level,
   margin-call and liquidation levels and the banners; the borrow and repay forms and the margin
   order form; then the open orders and the history. Every number is the API's; the page adds no
   rules of its own (the forms only stop an obviously wrong entry). */
import { useState } from "react";
import { useTranslation } from "react-i18next";

import { useMarginAccount, type MarginMode, type MarginTarget } from "../api/margin";
import { useMarket, useTickers } from "../api/trading";
import { MarginAccountPanel, MarginBanner } from "../components/margin/MarginAccountPanel";
import { MarginLoanForms } from "../components/margin/MarginLoanForms";
import { MarginOrderForm } from "../components/margin/MarginOrderForm";
import { MarginOrdersPanel } from "../components/margin/MarginOrdersPanel";
import { ErrorNotice } from "../components/ErrorNotice";
import { TickerHeader } from "../components/TickerHeader";
import { Tabs } from "../components/Tabs";
import { quoteOf } from "../trading/prefs";

export function MarginPage() {
  const { t } = useTranslation();
  const [mode, setMode] = useState<MarginMode>("CROSS");
  const [pair, setPair] = useState("BTCUSDT");
  const symbol = pair.trim().toUpperCase();
  const target: MarginTarget = { mode, symbol };
  const account = useMarginAccount(target);
  /* The pair's market is read here as on the futures page: the read subscribes the pair's stream,
     which gives the last price that margin values (the collateral and the level) are priced at. */
  const market = useMarket(symbol);
  const tickers = useTickers(quoteOf(symbol) || "USDT", "");
  const items = [
    { id: "CROSS" as const, label: t("marginPage.mode.CROSS") },
    { id: "ISOLATED" as const, label: t("marginPage.mode.ISOLATED") },
  ];

  return (
    <section aria-label={t("marginPage.title")} className="margin-page">
      {market.data !== undefined ? (
        <TickerHeader symbol={symbol} market={market.data} ticker={tickers.data?.find((row) => row.symbol === symbol)} heading={t("marginPage.title")} />
      ) : (
        <div className="page-head">
          <h1 id="page-title">{t("marginPage.title")}</h1>
        </div>
      )}
      <p className="hint">{t("marginPage.intro")}</p>
      <Tabs label={t("marginPage.modes")} items={items} value={mode} onChange={setMode} panelId="margin-panel" />
      {mode === "ISOLATED" ? (
        <label className="field margin-pair">
          <span>{t("marginPage.pair")}</span>
          <input value={pair} onChange={(event) => setPair(event.target.value)} autoComplete="off" />
        </label>
      ) : null}
      <div id="margin-panel" role="tabpanel" aria-label={t(`marginPage.mode.${mode}`)}>
        {account.isError ? <ErrorNotice error={account.error} /> : null}
        {account.data === undefined && !account.isError ? <p className="hint">{t("common.loading")}</p> : null}
        {account.data !== undefined && !account.data.open ? (
          <p className="notice" role="status">
            {t("marginPage.noAccount")}
          </p>
        ) : null}
        {account.data !== undefined && account.data.open ? (
          <>
            <MarginBanner account={account.data} />
            <div className="margin-grid">
              <div className="margin-main">
                <MarginAccountPanel account={account.data} />
                <MarginLoanForms target={target} account={account.data} />
              </div>
              <div className="margin-side">
                <MarginOrderForm symbol={symbol} />
              </div>
            </div>
          </>
        ) : null}
        {account.data !== undefined && !account.data.open ? <MarginOrderForm symbol={symbol} /> : null}
      </div>
      <MarginOrdersPanel symbol={mode === "ISOLATED" ? symbol : null} />
    </section>
  );
}
