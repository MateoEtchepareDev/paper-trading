import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router";

import { useTickers } from "../api/trading";
import type { Ticker } from "../api/types";
import { DataTable, type Column } from "../components/DataTable";
import { ErrorNotice } from "../components/ErrorNotice";
import { Tabs } from "../components/Tabs";
import { useLanguage } from "../i18n/useLanguage";
import { formatDecimal } from "../money/decimal";
import { favouritesOf, QUOTES, saveFavourites } from "../trading/prefs";

const STAR_ON = "★";
const STAR_OFF = "☆";

/* Every market of one quote asset: search, sort by any column, favourites kept in the browser.
   A row's symbol opens Spot for that market. */
export function MarketsPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const navigate = useNavigate();
  const [quote, setQuote] = useState<(typeof QUOTES)[number]>("USDT");
  const [search, setSearch] = useState("");
  const [favOnly, setFavOnly] = useState(false);
  const [favourites, setFavourites] = useState<string[]>(favouritesOf);
  const tickers = useTickers(quote, search);

  function toggleFavourite(symbol: string) {
    const next = favourites.includes(symbol)
      ? favourites.filter((item) => item !== symbol)
      : [...favourites, symbol];
    saveFavourites(next);
    setFavourites(next);
  }

  const rows = (Array.isArray(tickers.data) ? tickers.data : []).filter(
    (row) => !favOnly || favourites.includes(row.symbol),
  );
  const fmt = (value: string | null) => (value === null ? t("common.dash") : formatDecimal(value, locale));
  const pct = (value: string | null) =>
    value === null ? t("common.dash") : t("format.percent", { value: formatDecimal(value, locale, 2) });

  const columns: Column<Ticker>[] = [
    {
      key: "favourite",
      label: t("markets.favourite"),
      render: (row) => (
        <button
          type="button"
          className="ghost star"
          aria-pressed={favourites.includes(row.symbol)}
          aria-label={t("markets.favouriteOf", { symbol: row.symbol })}
          onClick={() => toggleFavourite(row.symbol)}
        >
          {favourites.includes(row.symbol) ? STAR_ON : STAR_OFF}
        </button>
      ),
    },
    {
      key: "symbol",
      label: t("markets.symbol"),
      sort: "text",
      value: (row) => row.symbol,
      render: (row) => (
        <button type="button" className="link" onClick={() => navigate(`/spot/${row.symbol}`)}>
          {row.symbol}
        </button>
      ),
    },
    { key: "price", label: t("markets.price"), sort: "decimal", value: (row) => row.last_price, align: "end", render: (row) => fmt(row.last_price) },
    {
      key: "change",
      label: t("markets.change"),
      sort: "decimal",
      value: (row) => row.change_pct ?? "0",
      align: "end",
      render: (row) => <span className={row.change_pct?.startsWith("-") ? "down" : "up"}>{pct(row.change_pct)}</span>,
    },
    { key: "high", label: t("markets.high"), sort: "decimal", value: (row) => row.high ?? "0", align: "end", render: (row) => fmt(row.high) },
    { key: "low", label: t("markets.low"), sort: "decimal", value: (row) => row.low ?? "0", align: "end", render: (row) => fmt(row.low) },
    { key: "volume", label: t("markets.volume"), sort: "decimal", value: (row) => row.quote_volume ?? "0", align: "end", render: (row) => fmt(row.quote_volume) },
  ];

  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{t("nav.markets")}</h1>
      <div className="toolbar">
        <Tabs
          label={t("markets.quote")}
          items={QUOTES.map((id) => ({ id, label: id }))}
          value={quote}
          onChange={setQuote}
        />
        <label className="field-inline">
          <span>{t("markets.search")}</span>
          <input type="search" value={search} onChange={(event) => setSearch(event.target.value)} />
        </label>
        <label className="toggle">
          <input type="checkbox" checked={favOnly} onChange={(event) => setFavOnly(event.target.checked)} />
          <span>{t("markets.favouritesOnly")}</span>
        </label>
      </div>
      {tickers.isError ? <ErrorNotice error={tickers.error} /> : null}
      {tickers.isPending ? <p className="hint">{t("common.loading")}</p> : null}
      <DataTable caption={t("markets.caption")} columns={columns} rows={rows} rowKey={(row) => row.symbol} empty={t("markets.empty")} />
    </section>
  );
}
