import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../src/api/client";
import type { FuturesPosition, Balance, Market } from "../src/api/types";
import { FuturesAccount } from "../src/components/FuturesAccount";
import { FuturesBrackets } from "../src/components/FuturesBrackets";
import { FuturesModes } from "../src/components/FuturesModes";
import { FuturesOrderForm } from "../src/components/FuturesOrderForm";
import { FuturesPanel } from "../src/components/FuturesPanel";
import "../src/i18n";
import {
  checkFuturesOrder,
  closeBody,
  EMPTY_FUTURES_VALUES,
  futuresBody,
  leverageProblem,
  type FuturesValues,
} from "../src/trading/futures";

const state = vi.hoisted(() => ({
  place: { mutate: vi.fn(), isPending: false, error: null as unknown },
  cancel: { mutate: vi.fn(), isPending: false, error: null as unknown },
  live: { mutate: vi.fn(), isPending: false, error: null as unknown },
  funding: { data: [] as unknown[], isError: false },
  account: { data: undefined as unknown, isError: false, error: null as unknown },
  brackets: { data: undefined as unknown, isError: false, error: null as unknown, isPending: false },
  save: { mutate: vi.fn(), isPending: false, error: null as unknown },
}));

vi.mock("../src/api/futures", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/futures")>()),
  usePlaceFuturesOrder: () => state.place,
  useCancelFuturesOrder: () => state.cancel,
  useSetFuturesLive: () => state.live,
  useFuturesOrders: () => ({ data: [], isError: false }),
  useFuturesFunding: () => state.funding,
  useFuturesAccount: () => state.account,
  useBrackets: () => state.brackets,
  useSaveBracket: () => state.save,
}));

vi.mock("../src/api/queries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/queries")>()),
  useIsAdmin: () => true,
}));

const RULES = { tick_size: "0.01", step_size: "0.001", min_qty: "0.001", min_notional: "5" };

function market(overrides: Partial<Market> = {}): Market {
  return {
    symbol: "BTCUSDT",
    status: "TRADING",
    last_price: "100",
    tick_size: "0.01",
    step_size: "0.001",
    min_qty: "0.001",
    min_notional: "5",
    maker_fee: "0.001",
    taker_fee: "0.001",
    stream: "live",
    bids: [],
    asks: [],
    ...overrides,
  };
}

const BALANCES: Balance[] = [{ asset: "USDT", free: "1000", locked: "0", value_usdt: "1000" }];

function renderWithClient(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const values = (overrides: Partial<FuturesValues>): FuturesValues => ({ ...EMPTY_FUTURES_VALUES, ...overrides });

beforeEach(() => {
  state.place = { mutate: vi.fn(), isPending: false, error: null };
  state.cancel = { mutate: vi.fn(), isPending: false, error: null };
  state.live = { mutate: vi.fn(), isPending: false, error: null };
  state.funding = { data: [], isError: false };
  state.account = { data: undefined, isError: false, error: null };
  state.brackets = { data: undefined, isError: false, error: null, isPending: false };
  state.save = { mutate: vi.fn(), isPending: false, error: null };
});

describe("futures rules", () => {
  it("caps leverage at 1 to 125 as whole numbers", () => {
    expect(leverageProblem("1")).toBeNull();
    expect(leverageProblem("125")).toBeNull();
    expect(leverageProblem("126")).toBe("futures.leverageRange");
    expect(leverageProblem("0")).toBe("futures.leverageRange");
    expect(leverageProblem("2.5")).toBe("futures.leverageInvalid");
  });

  it("names a blank field as required and a malformed one as not a number", () => {
    const problems = checkFuturesOrder("LIMIT", values({ price: "", quantity: "1" }), RULES);
    expect(problems.get("price")?.key).toBe("order.required");
    const bad = checkFuturesOrder("LIMIT", values({ price: "abc", quantity: "1" }), RULES);
    expect(bad.get("price")?.key).toBe("order.notNumber");
  });

  it("maps the spot filters onto the field they name, with their codes", () => {
    const tooSmall = checkFuturesOrder("MARKET", values({ quantity: "0.0001" }), RULES);
    expect(tooSmall.get("quantity")?.key).toBe("errors.filter_lot_size");
    const notional = checkFuturesOrder("LIMIT", values({ price: "1", quantity: "1" }), RULES);
    expect(notional.get("quantity")?.key).toBe("errors.filter_min_notional");
  });

  it("needs a stop for stop orders", () => {
    const problems = checkFuturesOrder("STOP_MARKET", values({ quantity: "1" }), RULES);
    expect(problems.get("stop")?.key).toBe("order.required");
    expect(problems.has("quantity")).toBe(false);
  });

  it("builds a post-only order as LIMIT_MAKER with reduce-only and the position side", () => {
    const body = futuresBody("POST_ONLY", "SELL", "BTCUSDT", values({ price: "100", quantity: "1" }), {
      reduceOnly: true,
      positionSide: "SHORT",
    });
    expect(body).toEqual({
      symbol: "BTCUSDT",
      side: "SELL",
      market: "futures",
      reduce_only: true,
      position_side: "SHORT",
      type: "LIMIT_MAKER",
      price: "100",
      quantity: "1",
    });
  });

  it("closes a short with a reduce-only buy for its size", () => {
    expect(closeBody("ETHUSDT", "-2.5", "BOTH")).toEqual({
      symbol: "ETHUSDT",
      side: "BUY",
      type: "MARKET",
      quantity: "2.5",
      market: "futures",
      reduce_only: true,
      position_side: "BOTH",
    });
  });
});

describe("futures order form", () => {
  it("sends a market buy with market futures and no spot fields", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={10} hedge={false} picked={null} />,
    );
    await user.click(screen.getByRole("tab", { name: "Market" }));
    await user.type(screen.getByLabelText(/^Quantity/), "0.5");
    await user.click(screen.getByRole("button", { name: "Buy BTC" }));
    expect(state.place.mutate).toHaveBeenCalledTimes(1);
    expect(state.place.mutate.mock.calls[0]?.[0]).toEqual({
      symbol: "BTCUSDT",
      side: "BUY",
      type: "MARKET",
      quantity: "0.5",
      market: "futures",
      reduce_only: false,
      position_side: "BOTH",
    });
  });

  it("shows the backend's error at the quantity field it names", async () => {
    state.place.mutate = vi.fn((_body: unknown, options: { onError: (error: unknown) => void }) =>
      options.onError(
        new ApiError(422, {
          code: "filter_lot_size",
          message: "Quantity is below the minimum.",
          hint: null,
          details: { location: "quantity" },
        }),
      ),
    );
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={10} hedge={false} picked={null} />,
    );
    await user.click(screen.getByRole("tab", { name: "Market" }));
    await user.type(screen.getByLabelText(/^Quantity/), "1");
    await user.click(screen.getByRole("button", { name: "Buy BTC" }));
    expect(screen.getByLabelText(/^Quantity/)).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent("does not fit the market quantity step or minimum");
  });

  it("shows the estimated initial margin from the leverage", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={20} hedge={false} picked={null} />,
    );
    await user.type(screen.getByLabelText(/^Price/), "100");
    await user.type(screen.getByLabelText(/^Quantity/), "2");
    expect(screen.getByText(/Initial margin/).closest("div")).toHaveTextContent("10");
  });

  it("asks for a position side only in hedge mode", () => {
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={1} hedge />,
    );
    expect(screen.getByLabelText("Position side")).toBeInTheDocument();
  });
});

describe("futures modes", () => {
  const LIVE = {
    symbol: "BTCUSDT",
    leverage: 5,
    margin_mode: "ISOLATED" as const,
    position_mode: "ONE_WAY" as const,
    trigger_price_type: "LAST" as const,
    bracket_max_leverage: 125,
    notional: "0",
  };

  it("refuses a leverage above 125 and does not send it", async () => {
    const user = userEvent.setup();
    renderWithClient(<FuturesModes symbol="BTCUSDT" live={LIVE} />);
    const input = screen.getByLabelText(/^Leverage/);
    await user.clear(input);
    await user.type(input, "126");
    expect(screen.getByRole("alert")).toHaveTextContent("1 to 125");
    expect(screen.getByRole("button", { name: "Apply leverage" })).toBeDisabled();
  });

  it("sends a margin mode change at once", async () => {
    const user = userEvent.setup();
    renderWithClient(<FuturesModes symbol="BTCUSDT" live={LIVE} />);
    await user.selectOptions(screen.getByLabelText("Margin mode"), "CROSS");
    expect(state.live.mutate).toHaveBeenCalledWith({ margin_mode: "CROSS" });
  });

  it("shows the backend's refusal for a mode change", () => {
    state.live.error = new ApiError(409, {
      code: "mode_change_refused",
      message: "Position mode cannot be changed if there exists open orders or positions.",
      hint: "close all positions and cancel all open orders first",
      details: { location: "position_mode" },
    });
    renderWithClient(<FuturesModes symbol="BTCUSDT" live={LIVE} />);
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Position mode cannot be changed if there exists open orders or positions.",
    );
  });
});

describe("futures positions", () => {
  const POSITIONS: FuturesPosition[] = [
    {
      symbol: "BTCUSDT",
      side: "LONG",
      size: "0.5",
      entry_price: "60000",
      mark_price: "60500",
      liquidation_price: "47690.76",
      margin_ratio: "0.1",
      margin: "3000",
      leverage: 20,
      unrealized_usdt: "250",
    },
    {
      symbol: "ETHUSDT",
      side: "SHORT",
      size: "-2",
      entry_price: "3000",
      mark_price: "3100",
      liquidation_price: null,
      margin_ratio: "0.05",
      margin: "300",
      leverage: 5,
      unrealized_usdt: "-200",
    },
  ];

  it("renders each position's API values and a dash for no liquidation price", () => {
    renderWithClient(<FuturesPanel symbol="BTCUSDT" positions={POSITIONS} hedge={false} />);
    const table = screen.getByRole("table", { name: "Positions" });
    const btc = within(table).getByRole("row", { name: /BTCUSDT/ });
    expect(btc).toHaveTextContent("60,000");
    expect(btc).toHaveTextContent("47,690.76");
    expect(btc).toHaveTextContent("250");
    const eth = within(table).getByRole("row", { name: /ETHUSDT/ });
    expect(eth).toHaveTextContent("Short");
    expect(within(eth).getAllByRole("cell")[5]).toHaveTextContent("–");
  });

  it("closes a position with a reduce-only order for its size", async () => {
    const user = userEvent.setup();
    renderWithClient(<FuturesPanel symbol="BTCUSDT" positions={POSITIONS} hedge={false} />);
    await user.click(screen.getByRole("button", { name: "Close the ETHUSDT position" }));
    expect(state.place.mutate).toHaveBeenCalledWith(closeBody("ETHUSDT", "-2", "BOTH"));
  });

  it("shows the empty message with no positions", () => {
    renderWithClient(<FuturesPanel symbol="BTCUSDT" positions={[]} hedge={false} />);
    expect(screen.getByText("No open positions.")).toBeInTheDocument();
  });
});

describe("leverage cap", () => {
  it("caps the leverage at the bracket's max leverage for the notional", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <FuturesModes symbol="BTCUSDT" live={{ symbol: "BTCUSDT", leverage: 5, margin_mode: "ISOLATED", position_mode: "ONE_WAY", trigger_price_type: "LAST", bracket_max_leverage: 20, notional: "60000" }} />,
    );
    const input = screen.getByLabelText(/^Leverage/);
    await user.clear(input);
    await user.type(input, "21");
    expect(screen.getByRole("alert")).toHaveTextContent("1 to 20");
    expect(screen.getByRole("button", { name: "Apply leverage" })).toBeDisabled();
  });
});

describe("funding tab", () => {
  it("lists the funding charges of the symbol", async () => {
    const user = userEvent.setup();
    state.funding = {
      isError: false,
      data: [{ time: 1_700_000_000_000, symbol: "BTCUSDT", rate: "0.0001", mark: "60000", amount: "-6" }],
    };
    renderWithClient(<FuturesPanel symbol="BTCUSDT" positions={[]} hedge={false} />);
    await user.click(screen.getByRole("tab", { name: "Funding" }));
    const table = screen.getByRole("table", { name: "Funding" });
    expect(within(table).getByRole("cell", { name: "-6" })).toBeInTheDocument();
  });

  it("says so when there are no charges", async () => {
    const user = userEvent.setup();
    renderWithClient(<FuturesPanel symbol="BTCUSDT" positions={[]} hedge={false} />);
    await user.click(screen.getByRole("tab", { name: "Funding" }));
    expect(screen.getByText("No funding charges yet.")).toBeInTheDocument();
  });
});

describe("account panel", () => {
  it("shows the balance, the available cash, the margin, the P&L and the ratio", () => {
    state.account = {
      isError: false,
      error: null,
      data: { asset: "USDT", wallet_balance: "1000", available: "700", margin_used: "300", unrealised_pnl: "-12.5", margin_ratio: "0.05" },
    };
    renderWithClient(<FuturesAccount />);
    expect(screen.getByText("Wallet balance").nextElementSibling).toHaveTextContent("1,000");
    expect(screen.getByText("Available").nextElementSibling).toHaveTextContent("700");
    expect(screen.getByText("Margin used").nextElementSibling).toHaveTextContent("300");
    expect(screen.getByText("Unrealized P&L (USDT)").nextElementSibling).toHaveTextContent("-12.5");
  });
});

describe("brackets editor", () => {
  const TIERS = [
    { floor: "0", cap: "50000", max_leverage: 125, mmr: "0.004", cum: "0" },
    { floor: "50000", cap: "250000", max_leverage: 100, mmr: "0.005", cum: "50" },
    { floor: "250000", cap: null, max_leverage: 50, mmr: "0.01", cum: "1300" },
  ];

  function loadBrackets() {
    state.brackets = {
      isError: false,
      error: null,
      isPending: false,
      data: {
        version: 1,
        generic: { symbol: "*", source: "generic", approximate: true, tiers: TIERS },
        symbols: [{ symbol: "BTCUSDT", source: "symbol", approximate: true, tiers: TIERS }],
      },
    };
  }

  it("marks the table approximate and names a refused field on its row", () => {
    loadBrackets();
    state.save.error = new ApiError(422, {
      code: "bracket_table_invalid",
      message: "Leverage bracket table is invalid.",
      hint: "expected a number as a string",
      details: { location: "tiers[1].mmr" },
    });
    renderWithClient(<FuturesBrackets />);
    expect(screen.getByText("Approximate")).toBeInTheDocument();
    const rows = screen.getAllByRole("row");
    expect(within(rows[1]!).queryByRole("alert")).toBeNull();
    expect(within(rows[2]!).getByRole("alert")).toHaveTextContent("The brackets are not valid.");
    expect(within(rows[2]!).getByRole("textbox", { name: "Tier 2, Maintenance margin rate" })).toHaveAttribute("aria-invalid", "true");
  });

  it("shows a refusal without a field at the table level", () => {
    loadBrackets();
    state.save.error = new ApiError(422, {
      code: "bracket_table_invalid",
      message: "Leverage bracket table is invalid.",
      hint: "",
      details: { location: "tiers" },
    });
    renderWithClient(<FuturesBrackets />);
    expect(screen.getByRole("alert")).toHaveTextContent("The brackets are not valid.");
  });

  it("sends the tiers with cum left to the backend and a blank cap as null", async () => {
    const user = userEvent.setup();
    loadBrackets();
    renderWithClient(<FuturesBrackets />);
    await user.click(screen.getByRole("button", { name: "Save brackets" }));
    const body = state.save.mutate.mock.calls[0]?.[0] as Array<{ cap: string | null; cum: null }>;
    expect(body[2]?.cap).toBeNull();
    expect(body.every((tier) => tier.cum === null)).toBe(true);
  });
});
