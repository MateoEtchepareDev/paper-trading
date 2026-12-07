/* The candle chart (TradingView Lightweight Charts, Apache 2.0). Colours come from the theme
   tokens, so the chart follows light and dark mode. The library's attribution logo stays on: its
   licence asks for it, so it is not switched off here. Prices are drawn as numbers; the values
   the person reads elsewhere are the API's decimal strings. */
import {
  CandlestickSeries,
  createChart,
  createSeriesMarkers,
  HistogramSeries,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  type ISeriesMarkersPluginApi,
  type SeriesMarker,
  type Time,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import { useCandles } from "../api/trading";
import type { Fill } from "../api/types";
import { useTheme } from "../theme/useTheme";
import { Tabs } from "./Tabs";

const TIMEFRAMES = ["1m", "5m", "15m", "1h", "4h", "1d"] as const;
export type Timeframe = (typeof TIMEFRAMES)[number];

const STEP_MS: Record<Timeframe, number> = {
  "1m": 60_000,
  "5m": 300_000,
  "15m": 900_000,
  "1h": 3_600_000,
  "4h": 14_400_000,
  "1d": 86_400_000,
};

interface Palette {
  up: string;
  down: string;
  text: string;
  grid: string;
}

function readPalette(): Palette {
  const style = getComputedStyle(document.documentElement);
  const read = (name: string) => style.getPropertyValue(name).trim();
  return {
    up: read("--up"),
    down: read("--down"),
    text: read("--dim"),
    grid: read("--line"),
  };
}

/* The bar a timestamp belongs to, in seconds, as the chart wants it. */
function barTime(ms: number, timeframe: Timeframe): UTCTimestamp {
  const step = STEP_MS[timeframe];
  return ((Math.floor(ms / step) * step) / 1000) as UTCTimestamp;
}

/* A horizontal line at a price (a stop level or an open order), drawn with the theme colours. */
export interface ChartLevel {
  price: number;
  title: string;
  tone: "up" | "down";
}

/* The fields of an order the chart needs: the symbol, side, type, and the prices it is placed at. */
export interface OpenOrder {
  symbol: string;
  side: string;
  type: string;
  price: string | null;
  stop_price: string | null;
}

export function CandleChart({
  symbol,
  fills,
  openOrders,
  levels = [],
}: {
  symbol: string;
  fills: Fill[];
  openOrders: readonly OpenOrder[];
  levels?: readonly ChartLevel[];
}) {
  const { t } = useTranslation();
  const { theme } = useTheme();
  const [timeframe, setTimeframe] = useState<Timeframe>("1h");
  const candles = useCandles(symbol, timeframe);
  const container = useRef<HTMLDivElement | null>(null);
  const chart = useRef<IChartApi | null>(null);
  const candlesSeries = useRef<ISeriesApi<"Candlestick"> | null>(null);
  const volumeSeries = useRef<ISeriesApi<"Histogram"> | null>(null);
  const markers = useRef<ISeriesMarkersPluginApi<Time> | null>(null);
  const lines = useRef<IPriceLine[]>([]);
  const levelLines = useRef<IPriceLine[]>([]);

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
    candlesSeries.current = api.addSeries(CandlestickSeries, {
      upColor: palette.up,
      downColor: palette.down,
      wickUpColor: palette.up,
      wickDownColor: palette.down,
      borderVisible: false,
    });
    volumeSeries.current = api.addSeries(HistogramSeries, {
      priceFormat: { type: "volume" },
      priceScaleId: "volume",
    });
    api.priceScale("volume").applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
    markers.current = createSeriesMarkers(candlesSeries.current, []);
    return () => {
      api.remove();
      chart.current = null;
      candlesSeries.current = null;
      volumeSeries.current = null;
      markers.current = null;
      lines.current = [];
    };
  }, []);

  useEffect(() => {
    const palette = readPalette();
    chart.current?.applyOptions({
      layout: { textColor: palette.text },
      grid: { vertLines: { color: palette.grid }, horzLines: { color: palette.grid } },
    });
    candlesSeries.current?.applyOptions({
      upColor: palette.up,
      downColor: palette.down,
      wickUpColor: palette.up,
      wickDownColor: palette.down,
    });
  }, [theme]);

  useEffect(() => {
    const series = candlesSeries.current;
    const volume = volumeSeries.current;
    if (!candles.data || series === null || volume === null) {
      return;
    }
    const palette = readPalette();
    series.setData(
      candles.data.map((c) => ({
        time: barTime(c.time, timeframe),
        open: Number(c.open),
        high: Number(c.high),
        low: Number(c.low),
        close: Number(c.close),
      })),
    );
    volume.setData(
      candles.data.map((c) => ({
        time: barTime(c.time, timeframe),
        value: Number(c.volume),
        color: Number(c.close) >= Number(c.open) ? palette.up : palette.down,
      })),
    );
    chart.current?.timeScale().fitContent();
  }, [candles.data, timeframe]);

  useEffect(() => {
    const plugin = markers.current;
    if (!candles.data || plugin === null) {
      return;
    }
    const bars = new Set(candles.data.map((c) => barTime(c.time, timeframe)));
    /* A fill inside the bar still forming is shown on the newest closed bar, so it marks at once. */
    const newest = candles.data.reduce<Time | null>((latest, c) => {
      const bar = barTime(c.time, timeframe);
      return latest === null || Number(bar) > Number(latest) ? bar : latest;
    }, null);
    const palette = readPalette();
    const list: SeriesMarker<Time>[] = fills
      .filter((fill) => fill.symbol === symbol)
      .flatMap((fill) => {
        const bar = barTime(fill.time, timeframe);
        if (bars.has(bar)) return [{ time: bar, fill }];
        return newest !== null && Number(bar) > Number(newest) ? [{ time: newest, fill }] : [];
      })
      .sort((a, b) => Number(a.time) - Number(b.time))
      .map(({ time, fill }) => ({
        time,
        position: fill.side === "BUY" ? "belowBar" : "aboveBar",
        shape: fill.side === "BUY" ? "arrowUp" : "arrowDown",
        color: fill.side === "BUY" ? palette.up : palette.down,
        text: t("chart.fillMarker", { side: t(`side.${fill.side}`) }),
      }));
    plugin.setMarkers(list);
    /* Test hook: how many fill markers and open-order lines the chart shows. */
    container.current?.setAttribute("data-markers", String(list.length));
  }, [candles.data, fills, symbol, t, timeframe]);

  useEffect(() => {
    const series = candlesSeries.current;
    if (series === null) {
      return;
    }
    for (const line of lines.current) {
      series.removePriceLine(line);
    }
    const palette = readPalette();
    lines.current = openOrders.flatMap((order) => {
      const price = order.price ?? order.stop_price;
      if (order.symbol !== symbol || price === null || price === undefined) {
        return [];
      }
      return [
        series.createPriceLine({
          price: Number(price),
          color: order.side === "BUY" ? palette.up : palette.down,
          lineWidth: 1,
          lineStyle: 2,
          axisLabelVisible: true,
          title: t("chart.openOrder", { side: t(`side.${order.side}`), type: t(`orderType.${order.type}`) }),
        }),
      ];
    });
    container.current?.setAttribute(
      "data-price-lines",
      String(lines.current.length + levelLines.current.length),
    );
  }, [openOrders, symbol, t]);

  useEffect(() => {
    const series = candlesSeries.current;
    if (series === null) {
      return;
    }
    for (const line of levelLines.current) {
      series.removePriceLine(line);
    }
    const palette = readPalette();
    levelLines.current = levels.map((level) =>
      series.createPriceLine({
        price: level.price,
        color: level.tone === "up" ? palette.up : palette.down,
        lineWidth: 1,
        lineStyle: 0,
        axisLabelVisible: true,
        title: level.title,
      }),
    );
    container.current?.setAttribute(
      "data-price-lines",
      String(lines.current.length + levelLines.current.length),
    );
  }, [levels]);

  return (
    <section className="chart-card" aria-labelledby="chart-title">
      <div className="chart-head">
        <h2 id="chart-title" className="sr-only">
          {t("chart.title", { symbol })}
        </h2>
        <Tabs
          label={t("chart.timeframe")}
          items={TIMEFRAMES.map((id) => ({ id, label: t(`timeframes.${id}`) }))}
          value={timeframe}
          onChange={setTimeframe}
        />
      </div>
      {candles.isError ? <p className="notice" role="alert">{t("chart.unavailable")}</p> : null}
      <div
        ref={container}
        className="chart"
        role="group"
        aria-label={t("chart.title", { symbol })}
      />
    </section>
  );
}
