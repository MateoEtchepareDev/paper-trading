/* Stored datasets: exchange, symbol, timeframe, range, candles and gaps. A download runs on the
   server (progress is shown here and the list refreshes when it finishes). Clicking a dataset
   previews its candles. */
import { useState, type FormEvent } from "react";
import { useTranslation } from "react-i18next";

import { useDatasets, useDownload, type Dataset } from "../api/research";
import { ErrorNotice } from "../components/ErrorNotice";
import { StoredCandleChart } from "../components/StoredCandleChart";
import { formatDateTime, formatNumber } from "../format/format";
import { useLanguage } from "../i18n/useLanguage";
import { TIMEFRAME_OPTIONS } from "../research/options";

export function DataPage() {
  const { t } = useTranslation();
  const { locale } = useLanguage();
  const datasets = useDatasets();
  const download = useDownload();
  const [preview, setPreview] = useState<Dataset | null>(null);
  const [symbol, setSymbol] = useState("BTCUSDT");
  const [timeframe, setTimeframe] = useState("1h");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    download.mutate({ symbol: symbol.trim().toUpperCase(), timeframe, start: from.trim(), end: to.trim() });
  }

  const rows = datasets.data ?? [];
  const result = download.data;

  return (
    <section aria-labelledby="page-title">
      <h1 id="page-title">{t("nav.data")}</h1>
      {datasets.isError ? <ErrorNotice error={datasets.error} /> : null}
      <div className="table-wrap">
        <table>
          <caption className="sr-only">{t("research.data.table")}</caption>
          <thead>
            <tr>
              <th scope="col">{t("research.data.exchange")}</th>
              <th scope="col">{t("research.form.symbol")}</th>
              <th scope="col">{t("research.form.timeframe")}</th>
              <th scope="col">{t("research.data.range")}</th>
              <th scope="col" className="num">{t("research.data.candles")}</th>
              <th scope="col" className="num">{t("research.data.gaps")}</th>
              <th scope="col"><span className="sr-only">{t("research.data.preview")}</span></th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={7} className="empty">{datasets.isPending ? t("research.loading") : t("research.data.empty")}</td>
              </tr>
            ) : (
              rows.map((row) => (
                <tr key={`${row.exchange}-${row.symbol}-${row.timeframe}`}>
                  <td>{row.exchange}</td>
                  <td>{row.symbol}</td>
                  <td>{t(`timeframes.${row.timeframe}`)}</td>
                  <td>
                    {formatDateTime(row.start, locale)} – {formatDateTime(row.end, locale)}
                  </td>
                  <td className="num">{formatNumber(row.candles, locale, 0)}</td>
                  <td className="num">{formatNumber(row.gaps, locale, 0)}</td>
                  <td>
                    <button type="button" className="ghost" onClick={() => setPreview(row)}>
                      {t("research.data.preview")}
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
      {preview ? (
        <StoredCandleChart
          symbol={preview.symbol}
          timeframe={preview.timeframe}
          start={preview.start}
          end={preview.end}
          markers={[]}
          label={t("research.data.previewLabel", { symbol: preview.symbol, timeframe: preview.timeframe })}
        />
      ) : null}
      <form className="card research-form" aria-label={t("research.data.downloadTitle")} onSubmit={submit}>
        <h2 className="panel-title">{t("research.data.downloadTitle")}</h2>
        <label className="field">
          <span>{t("research.form.symbol")}</span>
          <input value={symbol} onChange={(e) => setSymbol(e.target.value)} />
        </label>
        <label className="field">
          <span>{t("research.form.timeframe")}</span>
          <select value={timeframe} onChange={(e) => setTimeframe(e.target.value)}>
            {TIMEFRAME_OPTIONS.map((id) => (
              <option key={id} value={id}>{t(`timeframes.${id}`)}</option>
            ))}
          </select>
        </label>
        <label className="field">
          <span>{t("research.form.start")}</span>
          <input value={from} onChange={(e) => setFrom(e.target.value)} placeholder={t("research.form.dateExample")} />
        </label>
        <label className="field">
          <span>{t("research.form.end")}</span>
          <input value={to} onChange={(e) => setTo(e.target.value)} placeholder={t("research.form.dateExample")} />
        </label>
        {download.isError ? <ErrorNotice error={download.error} /> : null}
        {download.isPending ? (
          <div role="status">
            <progress aria-label={t("research.data.progress")} />
            <p className="hint">{t("research.data.downloading")}</p>
          </div>
        ) : null}
        {result ? (
          <p role="status">
            {t("research.data.result", {
              downloaded: result.downloaded,
              stored: result.already_stored,
              gaps: result.gaps.length,
            })}
          </p>
        ) : null}
        <button type="submit" className="submit buy" disabled={download.isPending}>
          {t("research.data.download")}
        </button>
      </form>
    </section>
  );
}
