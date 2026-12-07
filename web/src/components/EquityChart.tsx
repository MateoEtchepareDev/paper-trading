/* Equity as a line and drawdown as an area, on the theme colours. Values are drawn as numbers
   only; the table and the header show the API's strings. */
import {
  AreaSeries,
  createChart,
  LineSeries,
  type IChartApi,
  type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";

import { drawdownSeries, type TimedValue } from "../research/format";
import { readPalette } from "../research/palette";

export function EquityChart({
  points,
  benchmark = [],
  label,
}: {
  points: readonly TimedValue[];
  benchmark?: readonly TimedValue[];
  label: string;
}) {
  const { t } = useTranslation();
  const container = useRef<HTMLDivElement | null>(null);
  const chart = useRef<IChartApi | null>(null);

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
    api.priceScale("drawdown").applyOptions({ scaleMargins: { top: 0.75, bottom: 0 } });
    return () => {
      api.remove();
      chart.current = null;
    };
  }, []);

  useEffect(() => {
    const api = chart.current;
    if (api === null) {
      return;
    }
    const palette = readPalette();
    const equity = api.addSeries(LineSeries, { color: palette.accent, lineWidth: 2 });
    const hold = api.addSeries(LineSeries, {
      color: palette.text,
      lineWidth: 1,
      lineStyle: 2,
      priceLineVisible: false,
      lastValueVisible: false,
    });
    hold.setData(benchmark.map((p) => ({ time: (p.time / 1000) as UTCTimestamp, value: p.value })));
    const drawdown = api.addSeries(AreaSeries, {
      lineColor: palette.down,
      topColor: palette.down,
      bottomColor: "transparent",
      priceScaleId: "drawdown",
    });
    equity.setData(points.map((p) => ({ time: (p.time / 1000) as UTCTimestamp, value: p.value })));
    drawdown.setData(
      drawdownSeries(points).map((p) => ({ time: (p.time / 1000) as UTCTimestamp, value: p.value })),
    );
    api.timeScale().fitContent();
    container.current?.setAttribute("data-points", String(points.length));
    return () => {
      api.removeSeries(equity);
      api.removeSeries(hold);
      api.removeSeries(drawdown);
    };
  }, [points, benchmark]);

  return (
    <figure className="chart-card research-chart">
      <figcaption className="hint">{t("research.equity.caption")}</figcaption>
      <div ref={container} className="chart" role="group" aria-label={label} />
    </figure>
  );
}
