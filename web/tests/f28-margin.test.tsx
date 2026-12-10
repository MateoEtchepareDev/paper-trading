import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { MarginOpen } from "../src/api/margin";
import "../src/i18n";
import { MarginAccountPanel, MarginBanner } from "../src/components/margin/MarginAccountPanel";
import { MarginLoanForms } from "../src/components/margin/MarginLoanForms";
import { MarginOrderForm } from "../src/components/margin/MarginOrderForm";
import { TransferForm } from "../src/components/TransferForm";
import { FundingArbForm } from "../src/components/bots/FundingArbForm";

const state = vi.hoisted(() => ({
  borrow: { mutate: vi.fn(), isPending: false, error: null as unknown },
  repay: { mutate: vi.fn(), isPending: false, error: null as unknown },
  place: { mutate: vi.fn(), isPending: false, error: null as unknown },
  marginTransfer: { mutate: vi.fn(), isPending: false, error: null as unknown },
  futuresTransfer: { mutate: vi.fn(), isPending: false, error: null as unknown },
  preview: { mutate: vi.fn(), isPending: false, error: null as unknown },
  backtest: { mutate: vi.fn(), isPending: false, error: null as unknown },
  start: { mutate: vi.fn(), isPending: false, error: null as unknown },
  stop: { mutate: vi.fn(), isPending: false, error: null as unknown },
}));

vi.mock("../src/api/margin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/margin")>()),
  useBorrow: () => state.borrow,
  useRepay: () => state.repay,
  usePlaceMarginOrder: () => state.place,
  useMarginTransfer: () => state.marginTransfer,
}));

vi.mock("../src/api/futures", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/futures")>()),
  useFuturesTransfer: () => state.futuresTransfer,
}));

vi.mock("../src/api/trading", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/trading")>()),
  useWallet: () => ({ data: [{ asset: "USDT", free: "500", locked: "0", value_usdt: "500" }] }),
}));

vi.mock("../src/api/funding", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/funding")>()),
  usePreviewFunding: () => state.preview,
  useBacktestFunding: () => state.backtest,
  useStartFunding: () => state.start,
  useStopFunding: () => state.stop,
  useFundingState: () => ({ data: undefined }),
}));

function renderWithClient(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

const ACCOUNT: MarginOpen = {
  owner: "cross",
  open: true,
  mode: "CROSS",
  symbol: null,
  leverage: 3,
  status: "margin_call",
  level: "1.25",
  margin_call_level: "1.3",
  liquidation_level: "1.1",
  hourly_rate: "0.0001",
  liquidation_fee: "0.02",
  collateral: { BTC: "2" },
  loans: { USDT: { principal: "1000", interest: "0.2" } },
  interest_charged: "0.2",
  min_level: "1.25",
  liquidations: 0,
  bad_debt: "0",
  max_borrowable: { USDT: "5000" },
  trigger_prices: { BTC: { margin_call: "39019.5", liquidation: "33016.5" } },
};

beforeEach(() => {
  for (const value of Object.values(state)) {
    value.mutate = vi.fn();
    value.isPending = false;
    value.error = null;
  }
});

describe("margin account panel", () => {
  it("shows the level, the approximate badges and the call banner", () => {
    renderWithClient(
      <>
        <MarginBanner account={ACCOUNT} />
        <MarginAccountPanel account={ACCOUNT} />
      </>,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Margin call");
    expect(screen.getByTestId("margin-level")).toHaveTextContent("1.25");
    expect(screen.getAllByText("Approximate").length).toBeGreaterThan(0);
    expect(screen.getByRole("table", { name: "Assets, debt and trigger prices" })).toBeInTheDocument();
  });
});

describe("borrow and repay", () => {
  it("refuses a borrow above the maximum and sends a valid one", async () => {
    const user = userEvent.setup();
    renderWithClient(<MarginLoanForms target={{ mode: "CROSS", symbol: "BTCUSDT" }} account={ACCOUNT} />);
    const form = screen.getByRole("form", { name: "Borrow" });
    await user.type(within(form).getByLabelText("Amount"), "5001");
    expect(within(form).getByRole("button", { name: "Borrow USDT" })).toBeDisabled();
    await user.clear(within(form).getByLabelText("Amount"));
    await user.type(within(form).getByLabelText("Amount"), "250");
    await user.click(within(form).getByRole("button", { name: "Borrow USDT" }));
    expect(state.borrow.mutate).toHaveBeenCalledWith({ asset: "USDT", amount: "250", mode: "CROSS" }, expect.anything());
  });

  it("repay all fills the debt, interest included", async () => {
    const user = userEvent.setup();
    renderWithClient(<MarginLoanForms target={{ mode: "CROSS", symbol: "BTCUSDT" }} account={ACCOUNT} />);
    const form = screen.getByRole("form", { name: "Repay" });
    await user.click(within(form).getByRole("button", { name: "Repay all" }));
    expect(within(form).getByLabelText("Amount")).toHaveValue("1000.2");
  });
});

describe("margin order form", () => {
  it("places a margin order without a price for a market order", async () => {
    const user = userEvent.setup();
    renderWithClient(<MarginOrderForm symbol="BTCUSDT" />);
    expect(screen.getByText("Auto-borrow: when the free margin balance is short of the order, the shortfall is borrowed first, up to the maximum borrowable.")).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: /type/i }), "MARKET");
    await user.type(screen.getByRole("textbox", { name: /quantity/i }), "0.01");
    await user.click(screen.getByRole("button", { name: "Place Buy BTCUSDT (margin)" }));
    expect(state.place.mutate).toHaveBeenCalledWith({ symbol: "BTCUSDT", side: "BUY", type: "MARKET", quantity: "0.01" }, expect.anything());
  });
});

describe("transfer to margin", () => {
  it("moves spot to the margin account through the margin route", async () => {
    const user = userEvent.setup();
    renderWithClient(<TransferForm />);
    const form = screen.getByRole("form", { name: "Transfer" });
    await user.selectOptions(within(form).getByLabelText("To"), "margin");
    await user.type(within(form).getByLabelText("Amount"), "100");
    await user.click(within(form).getByRole("button", { name: "Move from Spot to Margin" }));
    expect(state.marginTransfer.mutate).toHaveBeenCalledWith(
      { asset: "USDT", amount: "100", mode: "CROSS", to_margin: true },
      expect.anything(),
    );
    expect(state.futuresTransfer.mutate).not.toHaveBeenCalled();
  });
});

describe("funding arbitrage form", () => {
  it("needs a reference price for the preview and starts with the settings", async () => {
    const user = userEvent.setup();
    renderWithClient(<FundingArbForm />);
    const preview = screen.getByRole("button", { name: "Preview" });
    expect(preview).toBeDisabled();
    await user.type(screen.getByLabelText("Reference spot price"), "50000");
    expect(preview).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Start" }));
    expect(state.start.mutate).toHaveBeenCalledWith(
      {
        bot: "funding_arb",
        params: {
          symbol: "BTCUSDT",
          investment: "1000",
          buffer_pct: "10",
          leverage: 2,
          entry_spread: "-0.1",
          exit_spread: "-0.1",
        },
      },
      expect.anything(),
    );
  });
});
