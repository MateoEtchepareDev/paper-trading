import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import type { Balance, Fees, Market } from "../src/api/types";
import { OrderBook } from "../src/components/OrderBook";
import { OrderForm } from "../src/components/OrderForm";
import "../src/i18n";

function market(overrides: Partial<Market> = {}): Market {
  return {
    symbol: "BTCUSDT",
    status: "TRADING",
    last_price: "100.2",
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

const FEES: Fees = { use_bnb: false, maker: "0.001", taker: "0.001" };
const BALANCES: Balance[] = [
  { asset: "USDT", free: "1000", locked: "0", value_usdt: "1000" },
  { asset: "BTC", free: "0.5", locked: "0", value_usdt: "50000" },
];

function renderWithClient(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe("order book", () => {
  it("shows at most 20 levels a side, asks highest first, with the spread", async () => {
    const asks = Array.from({ length: 25 }, (_, i) => [String(100.5 + i * 0.5), "1"]);
    const bids = Array.from({ length: 25 }, (_, i) => [String(100 - i * 0.5), "2"]);
    const onPick = vi.fn();
    render(<OrderBook market={market({ asks, bids })} onPick={onPick} />);

    const askList = screen.getByRole("list", { name: "Asks" });
    const bidList = screen.getByRole("list", { name: "Bids" });
    expect(within(askList).getAllByRole("button")).toHaveLength(20);
    expect(within(bidList).getAllByRole("button")).toHaveLength(20);
    const firstAsk = within(askList).getAllByRole("button")[0];
    expect(firstAsk).toHaveTextContent("110");
    expect(screen.getByText("Spread: 0.5")).toBeInTheDocument();
  });

  it("sorts levels by price, not by their text", () => {
    const asks = [["9", "1"], ["10", "1"], ["100", "1"]];
    render(<OrderBook market={market({ asks })} onPick={vi.fn()} />);
    const rows = within(screen.getByRole("list", { name: "Asks" })).getAllByRole("button");
    expect(rows.map((row) => row.querySelector("span")?.textContent)).toEqual(["100", "10", "9"]);
  });

  it("passes the clicked price to the form", async () => {
    const onPick = vi.fn();
    const user = userEvent.setup();
    render(<OrderBook market={market({ asks: [["100.5", "2"]], bids: [["100", "3"]] })} onPick={onPick} />);
    const asks = screen.getByRole("list", { name: "Asks" });
    await user.click(within(asks).getByText("100.5").closest("button") as HTMLButtonElement);
    expect(onPick).toHaveBeenCalledWith("100.5");
  });
});

describe("order form", () => {
  it("names the tick size when the price is not a multiple of it", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <OrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} fees={FEES} picked={null} />,
    );
    await user.type(screen.getByLabelText(/^Price/), "100.005");
    await user.type(screen.getByLabelText(/^Quantity/), "1");
    expect(screen.getByRole("alert")).toHaveTextContent("does not fit the market price step");
    expect(screen.getByRole("button", { name: "Buy BTC" })).toBeDisabled();
  });

  it("sizes the slider amount from the free balance, rounded down to the step", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <OrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} fees={FEES} picked={null} />,
    );
    await user.type(screen.getByLabelText(/^Price/), "3");
    fireEvent.change(screen.getByRole("slider"), { target: { value: "50" } });
    expect(screen.getByLabelText(/^Quantity/)).toHaveValue("166.666");
  });

  it("uses the price a book click picked", () => {
    renderWithClient(
      <OrderForm
        symbol="BTCUSDT"
        market={market()}
        balances={BALANCES}
        fees={FEES}
        picked={{ price: "99.99", seq: 1 }}
      />,
    );
    expect(screen.getByLabelText(/^Price/)).toHaveValue("99.99");
  });
});

describe("fee rates", () => {
  it("show the symbol's own rates, with the BNB discount when it is on", () => {
    const { unmount } = renderWithClient(
      <OrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} fees={FEES} picked={null} />,
    );
    expect(screen.getByText(/taker 0\.001\./)).toBeInTheDocument();
    unmount();
    renderWithClient(
      <OrderForm
        symbol="BTCUSDT"
        market={market()}
        balances={BALANCES}
        fees={{ ...FEES, use_bnb: true }}
        picked={null}
      />,
    );
    expect(screen.getByText(/maker 0\.00075, taker 0\.00075\./)).toBeInTheDocument();
  });
});

describe("order form balance check and required messages", () => {
  const SMALL: Balance[] = [{ asset: "USDT", free: "100", locked: "0", value_usdt: "100" }];

  it("refuses a limit buy that needs more quote than is free, with the backend's wording", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <OrderForm symbol="BTCUSDT" market={market()} balances={SMALL} fees={FEES} picked={null} />,
    );
    await user.type(screen.getByLabelText(/^Price/), "100");
    await user.type(screen.getByLabelText(/^Quantity/), "1.01");
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent("Account has insufficient balance for requested action.");
    expect(alert).toHaveTextContent("needs 101 USDT, free is 100 USDT");
  });

  it("accepts a limit buy that fits the free balance", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <OrderForm symbol="BTCUSDT" market={market()} balances={SMALL} fees={FEES} picked={null} />,
    );
    await user.type(screen.getByLabelText(/^Price/), "100");
    await user.type(screen.getByLabelText(/^Quantity/), "1");
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows 'required' only for a field that was touched", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <OrderForm symbol="BTCUSDT" market={market()} balances={SMALL} fees={FEES} picked={null} />,
    );
    expect(screen.queryByText("This field is required.")).toBeNull();
    await user.type(screen.getByLabelText(/^Price/), "1");
    await user.clear(screen.getByLabelText(/^Price/));
    expect(await screen.findByText("This field is required.")).toBeInTheDocument();
  });
});
