/* The replay chart (F27): candles for the revealed bars only. The bars come from the server up to
   the cursor, so nothing past it is drawn. The chart is redrawn in the theme colours. The number of
   bars it holds is in `data-bars`, so a test can read what is on the chart. */
import {
  CandlestickSeries,
  createChart,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";

import type { ReplayBar } from "../api/replay";
import { useTheme } from "../theme/useTheme";

interface Palette {
  up: string;
  down: string;
  text: string;
  grid: string;
}

function readPalette(): Palette {
  const style = getComputedStyle(document.documentElement);
  const read = (name: string) => style.getPropertyValue(name).trim();
  return { up: read("--up"), down: read("--down"), text: read("--dim"), grid: read("--line") };
}

interface Drawn {
  chart: IChartApi;
  series: ISeriesApi<"Candlestick">;
}

export function ReplayChart({
  bars,
  symbol,
  timeframe,
}: {
  bars: readonly ReplayBar[];
  symbol: string;
  timeframe: string;
}) {
  const { t } = useTranslation();
  const { theme } = useTheme();
  const container = useRef<HTMLDivElement | null>(null);
  const drawn = useRef<Drawn | null>(null);

  useEffect(() => {
    const node = container.current;
    if (node === null) return;
    const palette = readPalette();
    const chart = createChart(node, {
      autoSize: true,
      layout: { background: { color: "transparent" }, textColor: palette.text },
      grid: { vertLines: { color: palette.grid }, horzLines: { color: palette.grid } },
    });
    const series = chart.addSeries(CandlestickSeries, {
      upColor: palette.up,
      downColor: palette.down,
      borderVisible: false,
      wickUpColor: palette.up,
      wickDownColor: palette.down,
    });
    drawn.current = { chart, series };
    return () => {
      chart.remove();
      drawn.current = null;
    };
  }, [theme]);

  useEffect(() => {
    const current = drawn.current;
    if (current === null) return;
    current.series.setData(
      bars.map((bar) => ({
        time: Math.floor(bar.t / 1000) as UTCTimestamp,
        open: bar.o,
        high: bar.h,
        low: bar.l,
        close: bar.c,
      })),
    );
    current.chart.timeScale().fitContent();
  }, [bars, theme]);

  const last = bars.at(-1);
  return (
    <div
      className="replay-chart"
      role="group"
      aria-label={t("replay.chartLabel", { count: bars.length, symbol, timeframe })}
      data-bars={bars.length}
      data-last-close={last === undefined ? "" : String(last.c)}
    >
      <div ref={container} className="replay-chart-canvas" />
    </div>
  );
}
