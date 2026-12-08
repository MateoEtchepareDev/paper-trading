import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import "../src/i18n";
import type { SweepHeatmap as Heatmap, SweepRowView } from "../src/api/sweeps";
import { SweepForm } from "../src/components/sweep/SweepForm";
import { SweepHeatmap } from "../src/components/sweep/SweepHeatmap";
import { SweepTable } from "../src/components/sweep/SweepTable";

/* F22 web views: the heatmap is a real table with focusable cells whose names carry the values; the
   ranked table sorts by its headers; the form puts a backend field error on the input it names. */

function row(run: string, fast: number, slow: number, score: number | null): SweepRowView {
  return {
    run_id: run,
    status: score === null ? "failed" : "done",
    params: { fast, slow },
    score,
    total_return_pct: score,
    warnings: [],
    error: score === null ? "boom" : null,
    rank: null,
  };
}

const rows: SweepRowView[] = [row("R-1", 10, 30, 1), row("R-2", 10, 40, 3), row("R-3", 20, 40, 4), row("R-4", 20, 30, null)];

const heatmap: Heatmap = {
  x: { name: "fast", values: [10, 20] },
  y: { name: "slow", values: [30, 40] },
  metric: "total_return",
  cells: [
    [1, null],
    [3, 4],
  ],
};

function renderHeatmap(warning: string | null = "The best result is an isolated peak.") {
  return render(
    <MemoryRouter>
      <SweepHeatmap heatmap={heatmap} rows={rows} unit="pct" locale="en" metricLabel="Total return" warning={warning} />
    </MemoryRouter>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("sweep heatmap", () => {
  it("is a table with row and column headers, a captioned name and the warning above it", () => {
    renderHeatmap();
    const table = screen.getByRole("table", { name: "Total return for slow by fast. Each cell with a result links to its run." });
    expect(within(table).getAllByRole("columnheader").map((h) => h.textContent)).toEqual(["slow → fast", "10", "20"]);
    expect(within(table).getAllByRole("rowheader").map((h) => h.textContent)).toEqual(["30", "40"]);
    expect(screen.getByRole("note")).toHaveTextContent("isolated peak");
  });

  it("links each cell with a result to its run, and names every cell with its values", () => {
    renderHeatmap();
    const link = screen.getByRole("link", { name: "fast 10, slow 30: 1%" });
    expect(link).toHaveAttribute("href", "/runs/R-1");
    expect(screen.getByRole("link", { name: "fast 20, slow 40: 4%" })).toHaveAttribute("href", "/runs/R-3");
  });

  it("gives an empty cell a name that says there is no result, and keeps it focusable", () => {
    renderHeatmap();
    const empty = screen.getByRole("cell", { name: "fast 20, slow 30: no result (the run failed or did not finish)" });
    expect(empty).toHaveAttribute("tabindex", "0");
  });

  it("reaches every cell by the keyboard, in reading order", async () => {
    const user = userEvent.setup();
    renderHeatmap(null);
    await user.tab();
    expect(screen.getByRole("link", { name: "fast 10, slow 30: 1%" })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("cell", { name: /no result/ })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("link", { name: "fast 10, slow 40: 3%" })).toHaveFocus();
    await user.tab();
    expect(screen.getByRole("link", { name: "fast 20, slow 40: 4%" })).toHaveFocus();
  });

  it("has a legend in words that does not depend on the colour alone", () => {
    renderHeatmap(null);
    expect(screen.getByText("Darker is higher. Empty cells have no result.")).toBeInTheDocument();
  });
});

describe("sweep ranked table", () => {
  function renderTable() {
    return render(
      <MemoryRouter>
        <SweepTable rows={rows} paramNames={["fast", "slow"]} metricLabel="Score" unit="pct" locale="en" caption="Ranked" />
      </MemoryRouter>,
    );
  }

  function runOrder(): string[] {
    return screen.getAllByRole("link").map((link) => link.textContent ?? "");
  }

  it("keeps the API order first, then sorts by a header, and toggles the direction", async () => {
    const user = userEvent.setup();
    renderTable();
    expect(runOrder()).toEqual(["R-1", "R-2", "R-3", "R-4"]);

    await user.click(screen.getByRole("button", { name: "fast" }));
    expect(runOrder()).toEqual(["R-1", "R-2", "R-3", "R-4"]);
    expect(screen.getByRole("columnheader", { name: "fast" })).toHaveAttribute("aria-sort", "ascending");

    await user.click(screen.getByRole("button", { name: "fast" }));
    expect(screen.getByRole("columnheader", { name: "fast" })).toHaveAttribute("aria-sort", "descending");
    expect(runOrder()).toEqual(["R-3", "R-4", "R-1", "R-2"]);
  });

  it("sorts by the score with failed runs last in either direction", async () => {
    const user = userEvent.setup();
    renderTable();
    await user.click(screen.getByRole("button", { name: "Score" }));
    expect(runOrder()).toEqual(["R-1", "R-2", "R-3", "R-4"]);
    await user.click(screen.getByRole("button", { name: "Score" }));
    expect(runOrder()).toEqual(["R-3", "R-2", "R-1", "R-4"]);
  });
});

describe("sweep form errors", () => {
  it("shows a backend field error on the list value it names", async () => {
    const user = userEvent.setup();
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              error: {
                code: "invalid_value",
                message: "grid.fast[2]: fast must be a whole number",
                hint: null,
                details: { location: "grid.fast[2]" },
              },
            }),
            { status: 400, headers: { "content-type": "application/json" } },
          ),
      ),
    );
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <MemoryRouter>
          <SweepForm
            strategy="momentum"
            version={2}
            declared={{ fast: 10, slow: 30 }}
            prefill={{ symbol: "BTCUSDT", timeframe: "1h", start: "2026-01-01", end: "2026-02-01", initialQuote: "10000", params: {} }}
            runLink={null}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await user.click(screen.getByRole("checkbox", { name: "Sweep fast" }));
    await user.click(screen.getByRole("button", { name: "Add a value to fast" }));
    await user.click(screen.getByRole("button", { name: "Add a value to fast" }));
    await user.clear(screen.getByLabelText("Value 2 of fast"));
    await user.type(screen.getByLabelText("Value 2 of fast"), "20");
    await user.clear(screen.getByLabelText("Value 3 of fast"));
    await user.type(screen.getByLabelText("Value 3 of fast"), "30");
    await user.click(screen.getByRole("button", { name: "Start sweep" }));

    await waitFor(() => expect(screen.getByLabelText("Value 3 of fast")).toHaveAttribute("aria-invalid", "true"));
    expect(screen.getByLabelText("Value 1 of fast")).not.toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText("This value does not have the parameter's type.")).toBeInTheDocument();
  });
});
