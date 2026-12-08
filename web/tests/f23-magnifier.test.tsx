import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import i18n from "i18next";
import { afterEach, describe, expect, it, vi } from "vitest";

import "../src/i18n";
import type { Metrics } from "../src/api/research";
import { BacktestForm } from "../src/components/BacktestForm";
import { MagnifierPanel } from "../src/components/MagnifierPanel";

/* F23 web: the bar magnifier switch in the backtest form (off by default, sent as bar_magnifier),
   and the counts of a run's metrics in the run detail panel, in English and Spanish. */

function renderForm(onStarted = vi.fn()) {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <BacktestForm prefill={{ strategy: "trend@1", symbol: "BTCUSDT", timeframe: "1h" }} onStarted={onStarted} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage("en");
});

describe("bar magnifier switch", () => {
  it("is an off switch with its help text, and sends bar_magnifier when on", async () => {
    const posted: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        if (String(input).includes("/api/runs") && init?.method === "POST") {
          posted.push(JSON.parse(String(init.body)));
          return new Response(JSON.stringify({ run_id: "R-1", status: "queued" }), {
            status: 202,
            headers: { "content-type": "application/json" },
          });
        }
        return new Response("{}", { status: 200, headers: { "content-type": "application/json" } });
      }),
    );
    const onStarted = vi.fn();
    renderForm(onStarted);
    const magnifier = screen.getByRole("switch", { name: "Bar magnifier" });
    expect(magnifier).not.toBeChecked();
    expect(magnifier).toHaveAccessibleDescription(/smaller candles/);

    fireEvent.click(magnifier);
    expect(magnifier).toBeChecked();
    fireEvent.click(screen.getByRole("button", { name: "Run backtest" }));
    await waitFor(() => expect(onStarted).toHaveBeenCalled());
    expect(posted).toHaveLength(1);
    expect(posted[0]).toMatchObject({ bar_magnifier: true, timeframe: "1h", symbol: "BTCUSDT" });
  });

  it("is named in Spanish with no English in the form", async () => {
    await i18n.changeLanguage("es");
    renderForm();
    const magnifier = screen.getByRole("switch", { name: "Lupa de velas" });
    expect(magnifier).toHaveAccessibleDescription(/velas más pequeñas/);
    const form = screen.getByRole("form", { name: "Nueva prueba" });
    expect(form.textContent).not.toMatch(/Bar magnifier|Run backtest|Parameters/);
  });
});

/* The counts are the API's numbers: 3 ambiguous candles, 2 decided from smaller candles, 1 with
   the smaller candles missing and none still ambiguous. */
const COUNTS = {
  ambiguous_candles: 3,
  magnifier_resolved: 2,
  magnifier_missing: 1,
  magnifier_still_ambiguous: 0,
} as unknown as Metrics;

describe("magnifier counts in the run detail", () => {
  it("shows the setting and the four counts", () => {
    render(<MagnifierPanel metrics={COUNTS} enabled />);
    expect(screen.getByRole("heading", { name: "Bar magnifier" })).toBeVisible();
    expect(screen.getByText(/On: an ambiguous candle/)).toBeVisible();
    const values = screen.getAllByRole("definition").map((cell) => cell.textContent);
    expect(values).toEqual(["3", "2", "1", "0"]);
  });

  it("says it was off when the run did not use it", () => {
    render(<MagnifierPanel metrics={COUNTS} enabled={false} />);
    expect(screen.getByText(/Off: an ambiguous candle/)).toBeVisible();
  });

  it("is in Spanish", async () => {
    await i18n.changeLanguage("es");
    render(<MagnifierPanel metrics={COUNTS} enabled={false} />);
    expect(screen.getByRole("heading", { name: "Lupa de velas" })).toBeVisible();
    expect(screen.getByText("Velas ambiguas")).toBeVisible();
    expect(screen.queryByText(/Ambiguous candles|Still ambiguous/)).toBeNull();
  });
});
