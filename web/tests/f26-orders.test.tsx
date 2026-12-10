import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AlgoOrder } from "../src/api/algos";
import type { Balance, Market } from "../src/api/types";
import { AlgoForm } from "../src/components/bots/AlgoForm";
import { AlgoOrders } from "../src/components/bots/AlgoOrders";
import { FuturesGridForm } from "../src/components/bots/FuturesGridForm";
import { OrderListForm } from "../src/components/OrderListForm";
import "../src/i18n";
import { algoBody, algoProblems, DEFAULT_ALGO_VALUES, progressOf, type AlgoValues } from "../src/bots/algo";
import {
  DEFAULT_FUTURES_GRID,
  futuresGridParams,
  futuresGridProblems,
  futuresGridRows,
} from "../src/bots/futuresGrid";
import { emptyListValues, listBody, listProblems, legFields, pendingQuantityOf, type ListValues } from "../src/trading/lists";
import { checkFuturesOrder, expiryMs, futuresBody, EMPTY_FUTURES_VALUES, FUTURES_KINDS } from "../src/trading/futures";
import { FuturesOrderForm } from "../src/components/FuturesOrderForm";
import { OrderForm } from "../src/components/OrderForm";

const state = vi.hoisted(() => ({
  listPlace: { mutate: vi.fn(), isPending: false, error: null as unknown },
  place: { mutate: vi.fn(), isPending: false, error: null as unknown },
  algoPlace: { mutate: vi.fn(), isPending: false, error: null as unknown },
  algoCancel: { mutate: vi.fn(), isPending: false, error: null as unknown, isError: false },
  algoList: { data: undefined as AlgoOrder[] | undefined, isError: false, error: null as unknown },
  subs: { data: undefined as unknown, isError: false, error: null as unknown },
  preview: { mutate: vi.fn(), isPending: false, error: null as unknown },
  backtest: { mutate: vi.fn(), isPending: false, error: null as unknown },
  start: { mutate: vi.fn(), isPending: false, error: null as unknown },
  numbers: { data: undefined as unknown },
  account: { data: undefined as unknown, isError: false, error: null as unknown },
}));

vi.mock("../src/api/trading", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/trading")>()),
  usePlaceOrderList: () => state.listPlace,
  usePlaceOrder: () => state.place,
}));

vi.mock("../src/api/algos", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/algos")>()),
  usePlaceAlgoOrder: () => state.algoPlace,
  useCancelAlgoOrder: () => state.algoCancel,
  useAlgoOrders: () => state.algoList,
  useAlgoSubOrders: () => state.subs,
}));

vi.mock("../src/api/bots", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/bots")>()),
  usePreviewBot: () => state.preview,
  useBacktestBot: () => state.backtest,
  useStartBot: () => state.start,
  useBotNumbers: () => state.numbers,
}));

vi.mock("../src/api/futures", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/futures")>()),
  usePlaceFuturesOrder: () => state.place,
  useFuturesAccount: () => state.account,
}));

const RULES = { tick_size: "0.01", step_size: "0.001", min_qty: "0.001", min_notional: "5" };
const values = (overrides: Partial<typeof EMPTY_FUTURES_VALUES>) => ({ ...EMPTY_FUTURES_VALUES, ...overrides });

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

beforeEach(() => {
  vi.clearAllMocks();
  state.listPlace.isPending = false;
  state.algoPlace.isPending = false;
  state.algoList.data = undefined;
  state.numbers.data = undefined;
  state.account.data = undefined;
});

describe("futures take-profit, closePosition, time in force and attached legs", () => {
  it("lists the take-profit kinds after the stop kinds", () => {
    expect(FUTURES_KINDS.slice(-2)).toEqual(["TAKE_PROFIT", "TAKE_PROFIT_MARKET"]);
  });

  it("sends a closePosition stop without quantity or reduce-only", () => {
    const body = futuresBody("STOP_MARKET", "SELL", "BTCUSDT", values({ stop: "90" }), {
      reduceOnly: true,
      positionSide: "BOTH",
      closePosition: true,
    });
    expect(body).toEqual({
      symbol: "BTCUSDT",
      side: "SELL",
      market: "futures",
      reduce_only: false,
      position_side: "BOTH",
      close_position: true,
      type: "STOP_LOSS",
      stop: "90",
    });
    expect(checkFuturesOrder("STOP_MARKET", values({ stop: "90" }), RULES, true).size).toBe(0);
  });

  it("builds a take-profit limit with its trigger and price, and a take-profit market", () => {
    const limit = futuresBody("TAKE_PROFIT", "SELL", "BTCUSDT", values({ stop: "110", price: "109", quantity: "1" }), {
      reduceOnly: false,
      positionSide: "BOTH",
      tif: "GTC",
    });
    expect(limit).toMatchObject({ type: "TAKE_PROFIT", stop: "110", price: "109", quantity: "1", tif: "GTC" });
    const market = futuresBody("TAKE_PROFIT_MARKET", "BUY", "BTCUSDT", values({ stop: "80", quantity: "2" }), {
      reduceOnly: false,
      positionSide: "BOTH",
    });
    expect(market).toMatchObject({ type: "TAKE_PROFIT_MARKET", stop: "80", quantity: "2" });
    expect(checkFuturesOrder("TAKE_PROFIT", values({ quantity: "1" }), RULES).get("stop")?.key).toBe("order.required");
  });

  it("keeps the default time in force of a limit and sends GTD with its date in milliseconds", () => {
    const plain = futuresBody("LIMIT", "BUY", "BTCUSDT", values({ price: "100", quantity: "1" }), {
      reduceOnly: false,
      positionSide: "BOTH",
    });
    expect(plain).toMatchObject({ tif: "GTC" });
    const gtd = futuresBody("LIMIT", "BUY", "BTCUSDT", values({ price: "100", quantity: "1" }), {
      reduceOnly: false,
      positionSide: "BOTH",
      tif: "GTD",
      goodTillDate: 1_900_000_000_000,
    });
    expect(gtd).toMatchObject({ tif: "GTD", good_till_date: 1_900_000_000_000 });
    expect(expiryMs("")).toBeUndefined();
  });

  it("attaches a take profit and a stop loss only when their text is given", () => {
    const body = futuresBody("LIMIT", "BUY", "BTCUSDT", values({ price: "100", quantity: "1" }), {
      reduceOnly: false,
      positionSide: "BOTH",
      takeProfit: "120",
      stopLoss: "",
    });
    expect(body).toMatchObject({ take_profit: "120" });
    expect(body).not.toHaveProperty("stop_loss");
  });
});

describe("spot OTO and OTOCO lists", () => {
  it("needs the price and stop each pending type takes", () => {
    expect(legFields("LIMIT")).toEqual(["price"]);
    expect(legFields("MARKET")).toEqual([]);
    expect(legFields("STOP_LOSS_LIMIT")).toEqual(["stop", "price"]);
  });

  it("builds an OTO with the working quantity on its pending leg", () => {
    const values: ListValues = {
      ...emptyListValues("OTO"),
      working: "LIMIT",
      price: "100",
      quantity: "0.5",
      first: { type: "STOP_LOSS", price: "", stop: "95" },
    };
    expect(listBody("OTO", "BUY", "BTCUSDT", values)).toEqual({
      symbol: "BTCUSDT",
      side: "BUY",
      list_type: "OTO",
      working: { type: "LIMIT", quantity: "0.5", price: "100" },
      pending: [{ type: "STOP_LOSS", quantity: "0.5", stop: "95" }],
    });
    expect(listProblems("OTO", values).size).toBe(0);
  });

  it("sizes the pending legs of a buy after its fee, and keeps a sell's quantity", () => {
    const rates = { maker: "0.001", taker: "0.001" };
    expect(pendingQuantityOf("BUY", "0.001", rates, "0.00001")).toBe("0.00099");
    expect(pendingQuantityOf("SELL", "0.001", rates, "0.00001")).toBe("0.001");
    expect(pendingQuantityOf("BUY", "1", { maker: "0.002", taker: "0.001" }, "0.001")).toBe("0.998");
  });

  it("names the blank and malformed fields of an OTOCO", () => {
    const values: ListValues = {
      ...emptyListValues("OTOCO"),
      price: "100",
      quantity: "1",
      first: { type: "LIMIT_MAKER", price: "", stop: "" },
      second: { type: "STOP_LOSS", price: "", stop: "x" },
    };
    const problems = listProblems("OTOCO", values);
    expect(problems.get("above.price")).toBe("order.required");
    expect(problems.get("below.stop")).toBe("order.notNumber");
    const body = listBody("OTOCO", "SELL", "BTCUSDT", { ...values, second: { type: "STOP_LOSS", price: "", stop: "90" } });
    expect(body.pending).toEqual([
      { type: "LIMIT_MAKER", quantity: "1", price: "" },
      { type: "STOP_LOSS", quantity: "1", stop: "90" },
    ]);
  });

  it("starts an OTOCO with a limit maker above and a stop loss below", () => {
    expect(emptyListValues("OTOCO").first.type).toBe("LIMIT_MAKER");
    expect(emptyListValues("OTO").first.type).toBe("LIMIT");
  });

  it("places the working and pending legs from the form", async () => {
    const user = userEvent.setup();
    renderWithClient(<OrderListForm side="BUY" kind="OTOCO" symbol="BTCUSDT" market={market()} />);
    await user.type(screen.getByLabelText(/Price/, { selector: "#order-list-working-price" }), "100");
    await user.type(screen.getByLabelText(/Quantity/), "0.5");
    await user.type(screen.getByLabelText(/Price/, { selector: "#order-list-above-price" }), "110");
    await user.selectOptions(screen.getByLabelText("Type", { selector: "#order-list-below-type" }), "STOP_LOSS");
    await user.type(screen.getByLabelText(/Stop price/, { selector: "#order-list-below-stop" }), "95");
    await user.click(screen.getByRole("button", { name: /Place OTOCO order/ }));
    expect(state.listPlace.mutate).toHaveBeenCalledTimes(1);
    expect(state.listPlace.mutate.mock.calls[0]?.[0]).toMatchObject({
      list_type: "OTOCO",
      working: { type: "LIMIT", price: "100", quantity: "0.5" },
    });
  });

  it("offers OTO and OTOCO as order types on the spot form", () => {
    renderWithClient(<OrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} fees={undefined} picked={null} />);
    expect(screen.getByRole("tab", { name: "OTO" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "OTOCO" })).toBeInTheDocument();
  });
});

describe("futures order form with the new options", () => {
  it("shows the attached, time in force and closePosition controls", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={5} hedge={false} />,
    );
    await user.click(screen.getByRole("tab", { name: "Stop-Market" }));
    expect(screen.getByRole("checkbox", { name: "Close the whole position" })).toBeInTheDocument();
    await user.click(screen.getByRole("tab", { name: "Limit" }));
    expect(screen.getByRole("combobox", { name: "Time in force" })).toBeInTheDocument();
    await user.click(screen.getByRole("checkbox", { name: "Attach a take profit and a stop loss" }));
    expect(screen.getByLabelText(/Take-profit price/)).toBeInTheDocument();
    expect(screen.getByLabelText(/Stop-loss price/)).toBeInTheDocument();
  });
});

describe("TWAP and VP", () => {
  it("needs a quantity, a duration in range, and an urgency for VP", () => {
    const base: AlgoValues = { ...DEFAULT_ALGO_VALUES, quantity: "", duration: "100" };
    const problems = algoProblems(base);
    expect(problems.get("quantity")).toBe("order.required");
    expect(problems.get("duration")).toBe("algo.durationRange");
    expect(algoProblems({ ...base, quantity: "1", duration: "600" }).size).toBe(0);
  });

  it("sends the urgency for VP only and the limit only where allowed", () => {
    const vp = algoBody({ ...DEFAULT_ALGO_VALUES, kind: "VP", market: "spot", quantity: "1", duration: "86400", limitPrice: "100", urgency: "HIGH" });
    expect(vp).toMatchObject({ kind: "VP", urgency: "HIGH", duration_s: 86400 });
    expect(vp).not.toHaveProperty("limit_price");
    const twap = algoBody({ ...DEFAULT_ALGO_VALUES, quantity: "0.5", duration: "600", limitPrice: "100" });
    expect(twap).toMatchObject({ kind: "TWAP", limit_price: "100", duration_s: 600 });
    expect(twap).not.toHaveProperty("urgency");
  });

  it("reports the progress of an algo order from its executed quantity", () => {
    expect(progressOf({ executed: "0.25", quantity: "1" })).toBe(25);
    expect(progressOf({ executed: "0", quantity: "0" })).toBe(0);
  });

  it("places a TWAP from the form", async () => {
    const user = userEvent.setup();
    renderWithClient(<AlgoForm kind="TWAP" />);
    await user.type(screen.getByLabelText(/Quantity/), "0.5");
    await user.click(screen.getByRole("button", { name: "Place TWAP" }));
    expect(state.algoPlace.mutate).toHaveBeenCalledTimes(1);
    expect(state.algoPlace.mutate.mock.calls[0]?.[0]).toMatchObject({ kind: "TWAP", quantity: "0.5", duration_s: 3600 });
  });

  it("lists an algo order with its progress, average price and a cancel while it works", async () => {
    const user = userEvent.setup();
    state.algoList.data = [
      {
        algo_id: 7,
        owner: "manual",
        symbol: "BTCUSDT",
        side: "BUY",
        kind: "TWAP",
        quantity: "1",
        duration_s: 600,
        futures: false,
        urgency: null,
        limit_price: null,
        reduce_only: false,
        position_side: "BOTH",
        start_ms: 0,
        status: "WORKING",
        executed: "0.25",
        quote: "25",
        children: [1, 2],
        next_slot: 2,
        last_error: null,
        remaining: "0.75",
        average_price: "100",
      },
    ];
    renderWithClient(<AlgoOrders />);
    const row = screen.getByRole("row", { name: /BTCUSDT/ });
    expect(within(row).getByRole("progressbar", { name: /7/ })).toHaveAttribute("value", "25");
    expect(within(row).getByRole("button", { name: "Cancel algo order 7" })).toBeInTheDocument();
    await user.click(within(row).getByRole("button", { name: "Sub-orders (2)" }));
    expect(screen.getByRole("heading", { name: "Sub-orders of algo order 7" })).toBeInTheDocument();
  });
});

describe("Futures Grid", () => {
  it("builds the settings in the backend's names, with blank stops as null", () => {
    const params = futuresGridParams({ ...DEFAULT_FUTURES_GRID, triggerPrice: "", lowerStopPrice: "50000" });
    expect(params).toMatchObject({
      direction: "neutral",
      leverage: 5,
      grids: 10,
      trigger_price: null,
      lower_stop_price: "50000",
      on_stop: "keep",
    });
  });

  it("names the required numbers and the whole-number fields", () => {
    expect(futuresGridProblems({ ...DEFAULT_FUTURES_GRID, investment: "" }).get("investment")).toBe("order.required");
    expect(futuresGridProblems({ ...DEFAULT_FUTURES_GRID, grids: "2.5" }).get("grids")).toBe("futuresGrid.gridsInvalid");
    expect(futuresGridProblems(DEFAULT_FUTURES_GRID).size).toBe(0);
  });

  it("labels the numbers of a grid", () => {
    const t = ((key: string) => key) as unknown as Parameters<typeof futuresGridRows>[1];
    const rows = futuresGridRows(
      { grid_profit: "12.5", floating_pnl: "-1", total_pnl: "11.5", apr: "3.2", runtime_ms: 3_660_000, matched_trades: 4, position: "0.02", liquidation_price: null },
      t,
      "en",
    );
    expect(rows.map((row) => row.label)).toContain("futuresGrid.num.liquidation");
    expect(rows.find((row) => row.label === "futuresGrid.num.matched")?.value).toBe("4");
  });

  it("previews, backtests and starts from the form", async () => {
    const user = userEvent.setup();
    renderWithClient(<FuturesGridForm />);
    await user.click(screen.getByRole("button", { name: "Backtest" }));
    expect(state.backtest.mutate).toHaveBeenCalledTimes(1);
    expect(state.backtest.mutate.mock.calls[0]?.[0]).toMatchObject({ bot: "futures_grid" });
    await user.click(screen.getByRole("button", { name: "Create" }));
    expect(state.start.mutate).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Preview" }));
    expect(state.preview.mutate).toHaveBeenCalledTimes(1);
  });
});
