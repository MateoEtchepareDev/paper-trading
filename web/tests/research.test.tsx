import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { Guard, Metrics, TradeStats } from "../src/api/research";
import { CodeView } from "../src/components/CodeView";
import { GuardPanel } from "../src/components/GuardPanel";
import { MetricsTable } from "../src/components/MetricsTable";
import { MonthlyReturns } from "../src/components/MonthlyReturns";
import { drawdownSeries, metricText, parseIds, quoteAssetOf, runtimeMinutes } from "../src/research/format";
import { normalisedSeries } from "../src/research/format";
import { tokenizePython } from "../src/research/python";
import "../src/i18n";

const STATS = {
  trades: 42,
  win_rate_pct: 55,
  profit_factor: 1.4,
  expectancy: 3,
  avg_win: 40,
  avg_loss: -20,
  win_loss_ratio: 2,
  largest_win: 300,
  largest_loss: -120,
  worst_losing_streak: 4,
} as TradeStats;

const GUARD: Guard = {
  holdout: "off",
  attempts: 3,
  deflated_sharpe: 0.61,
  psr: 0.9,
  t_stat: 2.1,
  return_ci_low_pct: -1,
  return_ci_high_pct: 5,
};

const METRICS = {
  trades_all: STATS,
  trades_long: STATS,
  trades_short: STATS,
  monthly_returns: [{ year: 2026, month: 1, return_pct: 2.5 }],
  yearly_returns: [{ year: 2026, return_pct: 2.5 }],
  total_return_pct: 12.345,
  buy_and_hold_return_pct: -3,
  annual_return_pct: 8.5,
  max_drawdown_pct: -4.25,
  sharpe: 1.2345,
  sortino: 1.5,
  calmar: 2,
  round_trips: 42,
  win_rate_pct: 55,
  profit_factor: 1.4,
  fees_paid: 12.5,
  net_profit: 1234.5,
  final_equity: 11234.5,
  deflated_sharpe: 0.61,
  attempts: 3,
  psr: 0.9,
  t_stat: 2.1,
  return_ci_low_pct: -1,
  return_ci_high_pct: 5,
} as unknown as Metrics;

describe("python highlighter", () => {
  it("keeps every character of the line", () => {
    const line = "    if x >= 10:  # buy below the mean 'now'";
    const text = tokenizePython(line)
      .map((token) => token.text)
      .join("");
    expect(text).toBe(line);
  });

  it("marks keywords, numbers, strings and comments", () => {
    const kinds = tokenizePython('def f(): return 3 + "a" # note').filter((t) => t.kind !== "plain");
    expect(kinds.map((t) => [t.text, t.kind])).toEqual([
      ["def", "keyword"],
      ["f", "name"],
      ["return", "keyword"],
      ["3", "number"],
      ['"a"', "string"],
      ["# note", "comment"],
    ]);
  });
});

describe("research formatting", () => {
  it("formats metrics for the language and shows the missing mark for null", () => {
    expect(metricText(12.345, "pct", "en-US", "-")).toBe("12.35%");
    expect(metricText(1234.5, "ratio", "es-ES", "-")).toBe("1.234,5");
    expect(metricText(null, "pct", "en-US", "-")).toBe("-");
    expect(metricText(42, "count", "en-US", "-")).toBe("42");
  });

  it("parses comparison ids without duplicates or blanks", () => {
    expect(parseIds("r-1, r-2,,r-1, r-3 ")).toEqual(["r-1", "r-2", "r-3"]);
    expect(parseIds(null)).toEqual([]);
  });

  it("computes drawdown below the running peak and normalises curves to 100", () => {
    const dd = drawdownSeries([
      { time: 1, value: 100 },
      { time: 2, value: 120 },
      { time: 3, value: 90 },
    ]);
    expect(dd.map((p) => Math.round(p.value * 100) / 100)).toEqual([0, 0, -25]);
    const norm = normalisedSeries([
      { time: 1000, equity: "200" },
      { time: 2000, equity: "250" },
    ]);
    expect(norm).toEqual([
      { time: 1, value: 100 },
      { time: 2, value: 125 },
    ]);
  });

  it("finds the quote asset of a symbol from the known assets", () => {
    expect(quoteAssetOf("BTCUSDT", ["BTC", "USDT", "BNB"])).toBe("USDT");
    expect(quoteAssetOf("ETHBTC", ["ETH", "BTC", "USDT"])).toBe("BTC");
    expect(quoteAssetOf("BTCFDUSD", ["BTC", "FDUSD"])).toBe("FDUSD");
    expect(quoteAssetOf("XYZ", [])).toBe("USDT");
  });

  it("counts runtime in whole minutes and stops at the end time", () => {
    expect(runtimeMinutes({ created: 0, ended: 5 * 60_000 + 30_000 }, 1e9)).toBe(5);
    expect(runtimeMinutes({ created: 0, ended: null }, 3 * 60_000)).toBe(3);
  });
});

describe("research components", () => {
  it("numbers each line of the strategy code", () => {
    render(<CodeView code={"x = 1\ny = 2"} label="Strategy code" />);
    const region = screen.getByRole("region", { name: "Strategy code" });
    expect(region.querySelectorAll(".code-number")).toHaveLength(2);
    expect(region.textContent).toContain("y = 2");
  });

  it("shows every metric group with the API numbers formatted", () => {
    render(<MetricsTable metrics={METRICS} />);
    expect(screen.getByRole("table", { name: "Returns" })).toBeInTheDocument();
    expect(screen.getByText("12.35%")).toBeInTheDocument();
    expect(screen.getByText("1.235")).toBeInTheDocument();
  });

  it("splits the trade statistics into All, Long and Short columns", () => {
    render(<MetricsTable metrics={METRICS} />);
    for (const name of ["All", "Long", "Short"]) {
      expect(screen.getByRole("columnheader", { name })).toBeInTheDocument();
    }
  });

  it("translates a notice by its code, with the values formatted", () => {
    render(
      <GuardPanel
        guard={GUARD}
        notices={[{ code: "few_round_trips", message: "Fewer than 30 trades.", values: { trades: 42, minimum: 30 } }]}
        holdout="Off"
      />,
    );
    expect(screen.getByText("only 42 round trip(s); fewer than 30 is weak evidence")).toBeInTheDocument();
    expect(screen.getByText("Off")).toBeInTheDocument();
  });

  it("falls back to the API's English message for an unknown code", () => {
    render(
      <GuardPanel
        guard={GUARD}
        notices={[{ code: "brand_new_code", message: "A new note from the API.", values: {} }]}
        holdout="Off"
      />,
    );
    expect(screen.getByText("A new note from the API.")).toBeInTheDocument();
  });

  it("colours a gain and a loss in the monthly grid", () => {
    const { container } = render(
      <MonthlyReturns months={[{ year: 2026, month: 1, return_pct: 2.5 }]} years={[{ year: 2026, return_pct: 2.5 }]} />,
    );
    expect(container.querySelectorAll(".gain")).toHaveLength(2);
  });
});
