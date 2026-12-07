/* Equity curves of several runs on one chart, each normalised to 100 at its first point, so runs
   with different capital can be compared by their shape. */
import { LineSeries, createChart, type IChartApi, type UTCTimestamp } from "lightweight-charts";
import { useQueries } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";

import { equityQuery } from "../api/research";
import { normalisedSeries } from "../research/format";
import { readPalette } from "../research/palette";

const SERIES_COLOURS = ["--accent", "--up", "--down", "--text", "--dim"] as const;

export function EquityOverlay({ ids, label }: { ids: string[]; label: string }) {
  const { t } = useTranslation();
  const curves = useQueries({ queries: ids.map((id) => equityQuery(id)) });
  const container = useRef<HTMLDivElement | null>(null);
  const chart = useRef<IChartApi | null>(null);

  useEffect(() => {
    const node = container.current;
    if (node === null) return;
    const palette = readPalette();
    const api = createChart(node, {
      autoSize: true,
      layout: { background: { color: "transparent" }, textColor: palette.text },
      grid: { vertLines: { color: palette.grid }, horzLines: { color: palette.grid } },
      timeScale: { timeVisible: true, borderVisible: false },
    });
    chart.current = api;
    return () => {
      api.remove();
      chart.current = null;
    };
  }, []);

  useEffect(() => {
    const api = chart.current;
    if (api === null) return;
    const style = getComputedStyle(document.documentElement);
    const series = curves.flatMap((curve, index) => {
      const points = curve.data?.points;
      if (!points) return [];
      const token = SERIES_COLOURS[index % SERIES_COLOURS.length] ?? "--accent";
      const colour = style.getPropertyValue(token).trim();
      const line = api.addSeries(LineSeries, { color: colour, lineWidth: 2 });
      line.setData(
        normalisedSeries(points).map((p) => ({ time: p.time as UTCTimestamp, value: p.value })),
      );
      return [line];
    });
    api.timeScale().fitContent();
    return () => {
      for (const line of series) api.removeSeries(line);
    };
  }, [curves]);

  return (
    <figure className="chart-card research-chart">
      <figcaption className="hint">{t("research.compare.normalised")}</figcaption>
      <div ref={container} className="chart" role="group" aria-label={label} />
    </figure>
  );
}
