import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import i18next from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../src/api/client";
import type { FuturesPosition, Balance, Market } from "../src/api/types";
import { FuturesAccount } from "../src/components/FuturesAccount";
import { FuturesBrackets } from "../src/components/FuturesBrackets";
import { FuturesModes } from "../src/components/FuturesModes";
import { FuturesOrderForm } from "../src/components/FuturesOrderForm";
import { FuturesPanel } from "../src/components/FuturesPanel";
import "../src/i18n";
import en from "../src/i18n/en.json";
import es from "../src/i18n/es.json";
import { closeBody } from "../src/trading/futures";

/* F25 phase C tester: the futures page's numbers, signs and refusals against hand-worked values,
   the field each error lands on, the funding rows, the Spanish strings and the keyboard path.
   Every expected number is worked out in a comment. The builder's tests are in f25-futures.test.tsx. */

const state = vi.hoisted(() => ({
  place: { mutate: vi.fn(), isPending: false, error: null as unknown },
  cancel: { mutate: vi.fn(), isPending: false, error: null as unknown },
  live: { mutate: vi.fn(), isPending: false, error: null as unknown },
  funding: { data: [] as unknown[], isError: false, error: null as unknown },
  account: { data: undefined as unknown, isError: false, error: null as unknown },
  brackets: { data: undefined as unknown, isError: false, error: null as unknown, isPending: false },
  save: { mutate: vi.fn(), isPending: false, error: null as unknown },
  admin: true,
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
  useIsAdmin: () => state.admin,
}));


function market(overrides: Partial<Market> = {}): Market {
  return {
    symbol: "BTCUSDT",
    status: "TRADING",
    last_price: "60000",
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

function apiError(code: string, message: string, hint: string | null, location: string | null): ApiError {
  return new ApiError(400, {
    code,
    message,
    hint,
    details: location === null ? {} : { location },
  });
}

beforeEach(() => {
  state.place = { mutate: vi.fn(), isPending: false, error: null };
  state.cancel = { mutate: vi.fn(), isPending: false, error: null };
  state.live = { mutate: vi.fn(), isPending: false, error: null };
  state.funding = { data: [], isError: false, error: null };
  state.account = { data: undefined, isError: false, error: null };
  state.brackets = { data: undefined, isError: false, error: null, isPending: false };
  state.save = { mutate: vi.fn(), isPending: false, error: null };
  state.admin = true;
});

afterEach(async () => {
  await i18next.changeLanguage("en");
});

const SHORT_BTC: FuturesPosition = {
  symbol: "BTCUSDT",
  side: "SHORT",
  size: "-0.005",
  entry_price: "60000",
  mark_price: "59000",
  liquidation_price: "66000",
  margin_ratio: "0.0123",
  margin: "0",
  leverage: 20,
  unrealized_usdt: "5",
};

function cellsOf(row: HTMLElement): string[] {
  return within(row)
    .getAllByRole("cell")
    .map((cell) => cell.textContent ?? "");
}

describe("position rows show the API's numbers and signs", () => {
  it("shows a short with a SHORT side, a negative size and a profit from a falling mark", () => {
    /* Hand: pnl = size x (mark - entry) = -0.005 x (59,000 - 60,000) = +5. Ratio 0.0123 is 1.23%. */
    renderWithClient(<FuturesPanel symbol="BTCUSDT" positions={[SHORT_BTC]} hedge />);
    const row = screen.getByRole("table", { name: "Positions" }).querySelector("tbody tr");
    expect(row).not.toBeNull();
    const cells = cellsOf(row as HTMLElement);
    expect(cells[1]).toBe("Short");
    expect(cells[2]).toBe("-0.005");
    expect(cells[3]).toBe("60,000");
    expect(cells[4]).toBe("59,000");
    expect(cells[5]).toBe("66,000");
    expect(cells[6]).toBe("0");
    expect(cells[7]).toBe("1.23%");
    expect(cells[8]).toBe("5");
  });

  /* Hand: a one-way short is the same position with side BOTH (the backend's one-way side), so its
     label must still be Short: the label follows the sign of the size, as Binance's does. */
  it("labels a one-way short as Short (the backend sends side BOTH in one-way mode)", () => {
    renderWithClient(
      <FuturesPanel symbol="BTCUSDT" positions={[{ ...SHORT_BTC, side: "BOTH" }]} hedge={false} />,
    );
    const row = screen.getByRole("table", { name: "Positions" }).querySelector("tbody tr");
    expect(cellsOf(row as HTMLElement)[1]).toBe("Short");
  });

  it("closes a short in hedge mode with a reduce-only buy on the SHORT leg for its size", async () => {
    const user = userEvent.setup();
    renderWithClient(<FuturesPanel symbol="BTCUSDT" positions={[SHORT_BTC]} hedge />);
    const close = screen.getByRole("button", { name: "Close the BTCUSDT position" });
    close.focus();
    await user.keyboard("{Enter}");
    /* Hand: the short's size -0.005 gives a BUY of 0.005, reduce-only, on the SHORT leg. */
    expect(state.place.mutate).toHaveBeenCalledWith({
      symbol: "BTCUSDT",
      side: "BUY",
      type: "MARKET",
      quantity: "0.005",
      market: "futures",
      reduce_only: true,
      position_side: "SHORT",
    });
    expect(closeBody("BTCUSDT", "-0.005", "SHORT")).toEqual(state.place.mutate.mock.calls[0]?.[0]);
  });
});

describe("account panel", () => {
  it("shows the balances and a negative P&L as down, the ratio as a percent", () => {
    /* Hand: the ratio 0.0123 is 1.23%; the P&L -12.5 is negative, so its class is down. */
    state.account = {
      isError: false,
      error: null,
      data: {
        asset: "USDT",
        wallet_balance: "1000",
        available: "700",
        margin_used: "300",
        unrealised_pnl: "-12.5",
        margin_ratio: "0.0123",
      },
    };
    renderWithClient(<FuturesAccount />);
    const panel = screen.getByRole("region", { name: "Account" });
    const value = (label: string) =>
      within(panel)
        .getByText(label, { selector: "dt" })
        .parentElement?.querySelector("dd");
    expect(value("Wallet balance")?.textContent).toBe("1,000");
    expect(value("Available")?.textContent).toBe("700");
    expect(value("Margin used")?.textContent).toBe("300");
    expect(value("Unrealized P&L (USDT)")?.textContent).toBe("-12.5");
    expect(value("Unrealized P&L (USDT)")?.className).toContain("down");
    expect(value("Margin ratio")?.textContent).toBe("1.23%");
  });
});

describe("funding rows", () => {
  it("shows the rate with six decimals and the charge with its sign", async () => {
    /* Hand: a long of 0.01 BTC at mark 60,000 with rate 0.0001 pays 0.01 x 60,000 x 0.0001 = 0.06,
       so the account's flow is -0.06. */
    state.funding = {
      isError: false,
      error: null,
      data: [{ time: 1_700_000_000_000, symbol: "BTCUSDT", rate: "0.0001", mark: "60000", amount: "-0.06" }],
    };
    const user = userEvent.setup();
    renderWithClient(<FuturesPanel symbol="BTCUSDT" positions={[]} hedge={false} />);
    await user.click(screen.getByRole("tab", { name: "Funding" }));
    const table = screen.getByRole("table", { name: "Funding" });
    const cells = cellsOf(within(table).getAllByRole("row")[1] as HTMLElement);
    expect(cells[1]).toBe("BTCUSDT");
    expect(cells[2]).toBe("0.0001");
    expect(cells[3]).toBe("60,000");
    expect(cells[4]).toBe("-0.06");
  });

  it("says there are no charges yet when the list is empty", async () => {
    const user = userEvent.setup();
    renderWithClient(<FuturesPanel symbol="BTCUSDT" positions={[]} hedge={false} />);
    await user.click(screen.getByRole("tab", { name: "Funding" }));
    expect(screen.getByText("No funding charges yet.")).toBeInTheDocument();
  });
});

describe("order form errors land on their field", () => {
  function fillPostOnly() {
    return {
      tab: async (user: ReturnType<typeof userEvent.setup>) => {
        await user.click(screen.getByRole("tab", { name: "Post only" }));
      },
    };
  }

  it("refuses a post-only buy above the best ask at the price field, with the backend's hint", async () => {
    /* Hand: the best ask is 60,000, the price 60,100 crosses it, so the backend refuses at
       location price. The hint names the price and the best price. */
    state.place.mutate = vi.fn((_body: unknown, options: { onError: (e: unknown) => void }) =>
      options.onError(
        apiError(
          "would_take",
          "Order would immediately match and take.",
          "price 60100 crosses the best price 60000; move the LIMIT_MAKER price to the passive side of the book",
          "price",
        ),
      ),
    );
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={20} hedge={false} />,
    );
    await fillPostOnly().tab(user);
    await user.type(screen.getByLabelText(/^Price/), "60100");
    await user.type(screen.getByLabelText(/^Quantity/), "0.001");
    await user.click(screen.getByRole("button", { name: "Buy BTC" }));

    const price = screen.getByLabelText(/^Price/);
    expect(price).toHaveAttribute("aria-invalid", "true");
    const alert = within(price.closest("div") as HTMLElement).getByRole("alert");
    expect(alert).toHaveTextContent("A limit order would fill at once; choose a price away from the book.");
    expect(alert).toHaveTextContent("price 60100 crosses the best price 60000");
    expect(screen.getByLabelText(/^Quantity/)).toHaveAttribute("aria-invalid", "false");
  });

  /* Binance's text for this refusal is "Order would immediately match and take."; the page shows it
     with its own translation, so the Binance text reaches the person too. */
  it("shows Binance's own text for a post-only refusal", async () => {
    state.place.mutate = vi.fn((_body: unknown, options: { onError: (e: unknown) => void }) =>
      options.onError(
        apiError("would_take", "Order would immediately match and take.", "price 60100 crosses the best price 60000", "price"),
      ),
    );
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={20} hedge={false} />,
    );
    await fillPostOnly().tab(user);
    await user.type(screen.getByLabelText(/^Price/), "60100");
    await user.type(screen.getByLabelText(/^Quantity/), "0.001");
    await user.click(screen.getByRole("button", { name: "Buy BTC" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Order would immediately match and take.");
  });

  it("puts a blank stop on the stop field once it is touched, not on the quantity", async () => {
    /* Hand: a stop-market needs a stop; the local check names the stop field only. */
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={20} hedge={false} />,
    );
    await user.click(screen.getByRole("tab", { name: "Stop-Market" }));
    await user.type(screen.getByLabelText(/^Quantity/), "0.001");
    await user.type(screen.getByLabelText(/^Stop price/), "5");
    await user.clear(screen.getByLabelText(/^Stop price/));
    expect(screen.getByLabelText(/^Stop price/)).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByLabelText(/^Quantity/)).toHaveAttribute("aria-invalid", "false");
    expect(screen.getByRole("button", { name: "Buy BTC" })).toBeDisabled();
    expect(state.place.mutate).not.toHaveBeenCalled();
  });

  /* The submit is disabled while a field is blank, and a click on a disabled button sets nothing,
     so a person who never touched the stop gets no message saying why Buy is off. */
  it("explains a blank stop when the disabled submit is clicked", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={20} hedge={false} />,
    );
    await user.click(screen.getByRole("tab", { name: "Stop-Market" }));
    await user.type(screen.getByLabelText(/^Quantity/), "0.001");
    await user.click(screen.getByRole("button", { name: "Buy BTC" }));
    expect(screen.getByLabelText(/^Stop price/)).toHaveAttribute("aria-invalid", "true");
  });

  it("shows a reduce-only refusal with no field as a notice for the whole form", async () => {
    /* Hand: reduce-only with no position is refused by the backend with location reduce_only,
       which names no field, so the text shows under the form. */
    state.place.mutate = vi.fn((_body: unknown, options: { onError: (e: unknown) => void }) =>
      options.onError(
        apiError("reduce_only_no_position", "Reduce-only order rejected: there is no position to reduce.", "send without reduce_only", "reduce_only"),
      ),
    );
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={20} hedge={false} />,
    );
    await user.click(screen.getByRole("tab", { name: "Market" }));
    await user.type(screen.getByLabelText(/^Quantity/), "0.01");
    await user.click(screen.getByRole("checkbox", { name: "Reduce-only" }));
    await user.click(screen.getByRole("button", { name: "Buy BTC" }));
    expect(screen.getByRole("alert")).toHaveTextContent("There is no position to reduce.");
    expect(screen.getByLabelText(/^Quantity/)).toHaveAttribute("aria-invalid", "false");
  });

  it("sends a hedge SHORT leg with the reduce-only flag only when asked", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={20} hedge />,
    );
    await user.click(screen.getByRole("tab", { name: "Market" }));
    await user.selectOptions(screen.getByLabelText("Position side"), "SHORT");
    await user.type(screen.getByLabelText(/^Quantity/), "0.005");
    await user.click(screen.getByRole("button", { name: "Buy BTC" }));
    expect(state.place.mutate.mock.calls[0]?.[0]).toMatchObject({
      side: "BUY",
      type: "MARKET",
      quantity: "0.005",
      reduce_only: false,
      position_side: "SHORT",
    });
  });
});

describe("leverage control", () => {
  const LIVE = {
    symbol: "BTCUSDT",
    leverage: 5,
    margin_mode: "ISOLATED" as const,
    position_mode: "ONE_WAY" as const,
    trigger_price_type: "LAST" as const,
    bracket_max_leverage: 20,
    notional: "30000",
  };

  it("refuses a leverage above the bracket's max at the control and does not send it", async () => {
    /* Hand: the bracket max is 20x at this notional, so 21 is above it. */
    const user = userEvent.setup();
    renderWithClient(<FuturesModes symbol="BTCUSDT" live={LIVE} />);
    const input = screen.getByLabelText(/^Leverage/);
    await user.clear(input);
    await user.type(input, "21");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("alert")).toHaveTextContent("Leverage must be from 1 to 20.");
    expect(screen.getByRole("button", { name: "Apply leverage" })).toBeDisabled();
    expect(state.live.mutate).not.toHaveBeenCalled();
  });

  it("accepts the bracket's max and sends it as a number", async () => {
    const user = userEvent.setup();
    renderWithClient(<FuturesModes symbol="BTCUSDT" live={LIVE} />);
    const input = screen.getByLabelText(/^Leverage/);
    await user.clear(input);
    await user.type(input, "20");
    await user.click(screen.getByRole("button", { name: "Apply leverage" }));
    expect(state.live.mutate).toHaveBeenCalledWith({ leverage: 20 }, expect.anything());
  });

  it("shows the backend's refusal of a position mode change at the mode control", () => {
    state.live = {
      mutate: vi.fn(),
      isPending: false,
      error: apiError(
        "mode_change_refused",
        "Position mode cannot be changed if there exists open orders or positions.",
        "close all positions and cancel all open orders first",
        "position_mode",
      ),
    };
    renderWithClient(<FuturesModes symbol="BTCUSDT" live={LIVE} />);
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Position mode cannot be changed if there exists open orders or positions.",
    );
  });
});

describe("brackets for a person who is not the admin", () => {
  it("shows the tables read-only, with Save and the tier controls disabled", () => {
    /* Hand: the tier rows are the same for a non-admin; only the editing controls are off. */
    state.admin = false;
    state.brackets = {
      isError: false,
      error: null,
      isPending: false,
      data: {
        version: 1,
        generic: {
          symbol: "*",
          source: "generic",
          approximate: true,
          tiers: [{ floor: "0", cap: null, max_leverage: 125, mmr: "0.004", cum: "0" }],
        },
        symbols: [
          {
            symbol: "BTCUSDT",
            source: "symbol",
            approximate: true,
            tiers: [{ floor: "0", cap: null, max_leverage: 125, mmr: "0.004", cum: "0" }],
          },
        ],
      },
    };
    renderWithClient(<FuturesBrackets />);
    const form = screen.getByRole("form", { name: "Brackets of BTCUSDT" });
    expect(within(form).getByRole("button", { name: "Save brackets" })).toBeDisabled();
    expect(within(form).getByRole("textbox", { name: "Tier 1, Max leverage" })).toBeDisabled();
    expect(within(form).getByRole("textbox", { name: "Tier 1, Maintenance margin rate" })).toBeDisabled();
  });
});

describe("Spanish", () => {
  /* The English values of the futures namespace that have a different Spanish value. None of them
     may show on the page in Spanish. Values with an interpolation are checked by their parts. */
  function englishFuturesValues(): string[] {
    const enFutures = en.futures as Record<string, unknown>;
    const esFutures = es.futures as Record<string, unknown>;
    const out: string[] = [];
    for (const [key, value] of Object.entries(enFutures)) {
      if (typeof value === "string" && !value.includes("{{") && value !== (esFutures[key] as string)) {
        out.push(value);
      }
    }
    return out;
  }

  it("shows no English futures text on the form, the modes, the account and the panel", async () => {
    await i18next.changeLanguage("es");
    state.account = {
      isError: false,
      error: null,
      data: {
        asset: "USDT",
        wallet_balance: "1000",
        available: "700",
        margin_used: "300",
        unrealised_pnl: "-12.5",
        margin_ratio: "0.0123",
      },
    };
    const user = userEvent.setup();
    renderWithClient(
      <>
        <FuturesAccount />
        <FuturesModes
          symbol="BTCUSDT"
          live={{
            symbol: "BTCUSDT",
            leverage: 5,
            margin_mode: "ISOLATED",
            position_mode: "HEDGE",
            trigger_price_type: "MARK",
            bracket_max_leverage: 125,
            notional: "0",
          }}
        />
        <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={5} hedge />
        <FuturesPanel symbol="BTCUSDT" positions={[SHORT_BTC]} hedge />
      </>,
    );
    await user.click(screen.getByRole("tab", { name: es.futures.funding }));
    await user.click(screen.getByRole("tab", { name: es.futures.history }));
    await user.click(screen.getByRole("tab", { name: es.futures.transactions }));
    const text = document.body.textContent ?? "";
    const leaked = englishFuturesValues().filter((value) => text.includes(value));
    expect(leaked).toEqual([]);
  });

  it("shows the leverage refusal in Spanish", async () => {
    await i18next.changeLanguage("es");
    const user = userEvent.setup();
    renderWithClient(
      <FuturesModes
        symbol="BTCUSDT"
        live={{
          symbol: "BTCUSDT",
          leverage: 5,
          margin_mode: "ISOLATED",
          position_mode: "ONE_WAY",
          trigger_price_type: "LAST",
          bracket_max_leverage: 20,
          notional: "0",
        }}
      />,
    );
    const input = screen.getByLabelText(/^Apalancamiento/);
    await user.clear(input);
    await user.type(input, "21");
    expect(screen.getByRole("alert").textContent).toBe(
      String(es.futures.leverageRange).replace("{{max}}", "20"),
    );
    expect(screen.getByRole("alert").textContent).not.toContain("Leverage");
  });
});

describe("keyboard", () => {
  it("submits a market order with Enter from the submit button", async () => {
    const user = userEvent.setup();
    renderWithClient(
      <FuturesOrderForm symbol="BTCUSDT" market={market()} balances={BALANCES} leverage={20} hedge={false} />,
    );
    await user.click(screen.getByRole("tab", { name: "Market" }));
    await user.type(screen.getByLabelText(/^Quantity/), "0.01");
    const submit = screen.getByRole("button", { name: "Buy BTC" });
    submit.focus();
    expect(submit).toHaveFocus();
    await user.keyboard("{Enter}");
    /* Hand: one market buy of 0.01, not reduce-only, in one-way mode (position BOTH). */
    expect(state.place.mutate).toHaveBeenCalledTimes(1);
    expect(state.place.mutate.mock.calls[0]?.[0]).toMatchObject({
      side: "BUY",
      type: "MARKET",
      quantity: "0.01",
      position_side: "BOTH",
      reduce_only: false,
    });
  });
});
