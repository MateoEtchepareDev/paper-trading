import { render, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

import "../src/i18n";
import { i18n } from "../src/i18n";
import type { AgentRow } from "../src/api/agents";
import { RunningBots } from "../src/components/bots/RunningBots";

/* F21 running bots: a rebalancing session's row shows its live numbers from the API (targets
   against current shares, rebalances, buy and hold value, P&L against it), and no note. */
function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

const session = {
  agent_id: "ag_rebalance",
  driver: "bot.rebalance",
  symbols: ["BTCUSDT", "ETHUSDT", "BNBUSDT"],
  status: "running",
  wakes: 4,
  decisions_today: 4,
  equity: "1150.18",
  pnl: "150.18",
  positions: [],
} as unknown as AgentRow;

const numbers = {
  run_id: "ag_rebalance",
  bot: "rebalance",
  bot_numbers: {
    equity: "1150.18",
    pnl: "150.18",
    targets: { BTC: "50", ETH: "30", BNB: "20" },
    current: { BTC: "42.857142857142857142857142857", ETH: "34.285714285714285714285714286", BNB: "21.7" },
    rebalances: 1,
    hold_value: "1148.99",
    pnl_vs_hold: "1.19",
  },
};

function fetchRoutes(url: string): Response {
  if (url.startsWith("/api/live")) {
    return json([]);
  }
  if (url.startsWith("/api/agents?")) {
    return json([session]);
  }
  if (url === "/api/bots/live/ag_rebalance") {
    return json(numbers);
  }
  return json({ error: { code: "not_found", message: url, hint: null } }, 404);
}

function renderRunningBots() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <RunningBots />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("running rebalancing session", () => {
  it("shows the live numbers from the API and no note", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => fetchRoutes(String(input))),
    );
    await i18n.changeLanguage("en");
    renderRunningBots();

    const table = await screen.findByRole("table", { name: "Running bots" });
    const list = await within(table).findByLabelText("Bot numbers");
    expect(within(list).getByText("Buy and hold value")).toBeInTheDocument();
    expect(within(list).getByText("1,148.99")).toBeInTheDocument();
    expect(within(list).getByText("P&L vs buy and hold")).toBeInTheDocument();
    expect(within(list).getByText("1.19")).toBeInTheDocument();
    expect(within(list).getByText("Rebalances")).toBeInTheDocument();
    expect(within(list).getByText("1")).toBeInTheDocument();
    expect(within(list).getByText("target 50%, now 42.9%")).toBeInTheDocument();
    expect(within(list).getByText("target 30%, now 34.3%")).toBeInTheDocument();
    expect(within(list).getByText("target 20%, now 21.7%")).toBeInTheDocument();
    expect(screen.queryByText(/not in the agent API/)).not.toBeInTheDocument();
  });

  it("says the benchmark is missing when the session has no start prices", async () => {
    const legacy = { ...numbers, bot_numbers: { ...numbers.bot_numbers, hold_value: null, pnl_vs_hold: null } };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) =>
        String(input) === "/api/bots/live/ag_rebalance" ? json(legacy) : fetchRoutes(String(input)),
      ),
    );
    renderRunningBots();

    const table = await screen.findByRole("table", { name: "Running bots" });
    const list = await within(table).findByLabelText("Bot numbers");
    expect(within(list).getAllByText("none")).toHaveLength(2);
    expect(within(list).getByText("target 50%, now 42.9%")).toBeInTheDocument();
  });
});
