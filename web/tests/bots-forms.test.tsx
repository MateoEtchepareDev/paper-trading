import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import "../src/i18n";
import { i18n } from "../src/i18n";
import { BotForm } from "../src/components/bots/BotForm";

/* F21 web forms: the backend's field errors show at the input they name, and a preview draws the
   grid levels on the chart and lists them. The chart is replaced by a probe that records its
   levels; the candle data is not needed for these checks. */
const chartLevels: { price: number; tone: string }[][] = [];

vi.mock("../src/components/CandleChart", () => ({
  CandleChart: (props: { levels?: { price: number; tone: string }[] }) => {
    chartLevels.push(props.levels ?? []);
    return <div data-testid="chart" data-levels={(props.levels ?? []).length} />;
  },
}));

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const gridPreview = {
  bot: "grid",
  symbol: "BTCUSDT",
  reference_price: "60000",
  levels: ["54000", "60000", "66000"],
  quote_per_grid: "333.33",
  profit_per_grid_gross: "10",
  profit_per_grid_net: "9.8",
  funds_needed: "1000",
  base_to_buy: "0.00555",
  warnings: [],
};

function renderForm(kind: "grid" | "dca" | "rebalance" = "grid") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <BotForm kind={kind} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  chartLevels.length = 0;
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("grid form", () => {
  it("shows the backend's field errors at the inputs they name", async () => {
    const error = {
      error: {
        code: "bot_params",
        message: "2 setting(s) of the grid bot need changes",
        hint: "swap the two",
        details: {
          upper_price: "must be above the lower price. swap the two",
          grids: "1 is below 2. between 2 and 150",
          location: "upper_price",
        },
      },
    };
    vi.stubGlobal("fetch", vi.fn(async () => json(error, 400)));
    renderForm();

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));

    const upper = await screen.findByLabelText("Upper price");
    await waitFor(() => expect(upper).toHaveAttribute("aria-invalid", "true"));
    expect(document.getElementById(upper.getAttribute("aria-describedby")?.split(" ").find((id) => id.endsWith("-error")) ?? "")?.textContent).toBe(
      "Must be above the lower price.",
    );
    const grids = screen.getByLabelText("Number of grids");
    expect(grids).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByText("1 is below the minimum 2.")).toBeInTheDocument();
    expect(screen.getByLabelText("Investment (quote)")).not.toHaveAttribute("aria-invalid");
  });

  it("draws the preview levels on the chart and lists them, and only then allows Create", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => json(gridPreview)),
    );
    renderForm();

    const create = screen.getByRole("button", { name: "Create" });
    expect(create).toBeDisabled();

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));

    await screen.findByTestId("chart");
    expect(chartLevels.at(-1)).toEqual([
      { price: 54000, title: "Grid level", tone: "up" },
      { price: 60000, title: "Grid level", tone: "up" },
      { price: 66000, title: "Grid level", tone: "down" },
    ]);
    const table = screen.getByRole("table", { name: "Grid levels" });
    expect(within(table).getAllByRole("row")).toHaveLength(4);
    expect(within(table).getByText("66,000")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create" })).toBeEnabled();
  });

  it("asks for a new preview when a setting changes after the preview", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(gridPreview)));
    renderForm();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    await screen.findByRole("table", { name: "Grid levels" });

    fireEvent.change(screen.getByLabelText("Number of grids"), { target: { value: "12" } });

    expect(screen.getByRole("button", { name: "Create" })).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("The settings changed since the preview.");
  });

  it("shows the Spanish labels and messages with no English words", async () => {
    await i18n.changeLanguage("es");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json(
          {
            error: {
              code: "bot_params",
              message: "1 setting",
              hint: null,
              details: { grids: "1 is below 2. between 2 and 150", location: "grids" },
            },
          },
          400,
        ),
      ),
    );
    renderForm();

    expect(screen.getByLabelText("Inversión (cotización)")).toBeInTheDocument();
    expect(screen.getByLabelText("Número de cuadrículas")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Vista previa" }));

    expect(await screen.findByText("1 está por debajo del mínimo 2.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Backtest" })).toBeInTheDocument();
    await i18n.changeLanguage("en");
  });
});

describe("DCA form", () => {
  it("draws the trigger prices and lists each DCA order", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json({
          bot: "dca",
          symbol: "BTCUSDT",
          reference_price: "60000",
          base_order: "100",
          round_quote_max: "300",
          dca_levels: [
            { index: 1, trigger: "59400", size: "100", cumulative_pct: "1" },
            { index: 2, trigger: "58806", size: "100", cumulative_pct: "2" },
          ],
        }),
      ),
    );
    renderForm("dca");

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));

    const table = await screen.findByRole("table", { name: "DCA trigger prices" });
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    expect(chartLevels.at(-1)).toEqual([
      { price: 59400, title: "DCA 1", tone: "down" },
      { price: 58806, title: "DCA 2", tone: "down" },
    ]);
    expect(screen.getByRole("button", { name: "Create" })).toBeEnabled();
  });
});

describe("rebalance form", () => {
  it("shows the planned orders from the preview", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json({
          bot: "rebalance",
          quote: "USDT",
          investment: "1000",
          targets: { BTC: "50", ETH: "50" },
          trigger: "threshold",
          interval: "1d",
          timeframe: "1h",
          orders: [{ symbol: "BTCUSDT", side: "buy", quantity: "0.00833", price: "60000" }],
          warnings: [],
        }),
      ),
    );
    renderForm("rebalance");

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));

    const orders = await screen.findByRole("table", { name: "Planned orders" });
    expect(within(orders).getByText("Buy")).toBeInTheDocument();
    expect(within(orders).getByText("0.00833")).toBeInTheDocument();
  });
});
