/* Stored candles for a run or a dataset preview, with optional markers (trade entries and exits).
   The candles come from GET /api/data/candles, so the chart shows the data the backtest used. */
import {
  CandlestickSeries,
  createChart,
  createSeriesMarkers,
  type IChartApi,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";

import { useStoredCandles } from "../api/research";
import { readPalette } from "../research/palette";

export interface ChartMarker {
  time: number;
  kind: "entry" | "exit";
  label: string;
  price: number;
}

const STEP_MS: Record<string, number> = {
  "1m": 60_000,
  "5m": 300_000,
  "15m": 900_000,
  "1h": 3_600_000,
  "4h": 14_400_000,
  "1d": 86_400_000,
};

function stepOf(timeframe: string): number {
  return STEP_MS[timeframe] ?? 3_600_000;
}

export function StoredCandleChart({
  symbol,
  timeframe,
  start,
  end,
  markers,
  focus = null,
  label,
}: {
  symbol: string;
  timeframe: string;
  start: number;
  end: number;
  markers: readonly ChartMarker[];
  focus?: number | null;
  label: string;
}) {
  const { t } = useTranslation();
  const candles = useStoredCandles(symbol, timeframe, String(start), String(end));
  const container = useRef<HTMLDivElement | null>(null);
  const chart = useRef<IChartApi | null>(null);
  const series = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const plugin = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const served = candles.data?.timeframe ?? timeframe;

  useEffect(() => {
    if (focus === null || chart.current === null) {
      return;
    }
    const half = 20 * stepOf(served);
    chart.current.timeScale().setVisibleRange({
      from: ((focus - half) / 1000) as UTCTimestamp,
      to: ((focus + half) / 1000) as UTCTimestamp,
    });
  }, [focus, served]);

  useEffect(() => {
    const node = container.current;
    if (node === null) {
      return;
    }
    const palette = readPalette();
    const api = createChart(node, {
      autoSize: true,
      layout: { background: { color: "transparent" }, textColor: palette.text },
      grid: { vertLines: { color: palette.grid }, horzLines: { color: palette.grid } },
      timeScale: { timeVisible: true, borderVisible: false },
      rightPriceScale: { borderVisible: false },
    });
    chart.current = api;
    series.current = api.addSeries(CandlestickSeries, {
      upColor: palette.up,
      downColor: palette.down,
      wickUpColor: palette.up,
      wickDownColor: palette.down,
      borderVisible: false,
    });
    plugin.current = createSeriesMarkers(series.current, []);
    return () => {
      api.remove();
      chart.current = null;
      series.current = null;
      plugin.current = null;
    };
  }, []);

  useEffect(() => {
    const target = series.current;
    if (!candles.data || target === null) {
      return;
    }
    const step = stepOf(candles.data.timeframe);
    target.setData(
      candles.data.candles.map((c) => ({
        time: (c.time / 1000) as UTCTimestamp,
        open: Number(c.open),
        high: Number(c.high),
        low: Number(c.low),
        close: Number(c.close),
      })),
    );
    chart.current?.timeScale().fitContent();
    container.current?.setAttribute("data-step", String(step));
  }, [candles.data]);

  const shown = useMemo<SeriesMarker<Time>[]>(() => {
    const step = stepOf(served);
    return markers
      .map((marker) => {
        const bar = Math.floor(marker.time / step) * step;
        return { bar, marker };
      })
      .sort((a, b) => a.bar - b.bar)
      .map(({ bar, marker }) => ({
        time: (bar / 1000) as UTCTimestamp,
        position: marker.kind === "entry" ? "belowBar" : "aboveBar",
        shape: marker.kind === "entry" ? "arrowUp" : "arrowDown",
        color: marker.kind === "entry" ? readPalette().up : readPalette().down,
        text: marker.label,
      }));
  }, [markers, served]);

  useEffect(() => {
    if (plugin.current === null) {
      return;
    }
    plugin.current.setMarkers(shown);
    container.current?.setAttribute("data-markers", String(shown.length));
  }, [shown]);

  return (
    <figure className="chart-card research-chart">
      {candles.isError ? (
        <p className="notice" role="alert">
          {t("research.candles.unavailable")}
        </p>
      ) : null}
      {typeof candles.data?.holdout_cutoff === "number" ? (
        <p className="hint">{t("research.candles.holdout")}</p>
      ) : null}
      {candles.data?.resampled_from ? (
        <p className="hint">
          {t("research.candles.resampled", { from: candles.data.resampled_from, to: candles.data.timeframe })}
        </p>
      ) : null}
      <div ref={container} className="chart" role="group" aria-label={label} />
    </figure>
  );
}
