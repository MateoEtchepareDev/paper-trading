import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ReplayOrder, ReplayView } from "../src/api/replay";
import "../src/i18n";
import { ReplayChart } from "../src/components/ReplayChart";
import { ReplayControls } from "../src/components/ReplayControls";
import { ReplayOrderForm } from "../src/components/ReplayOrderForm";

const state = vi.hoisted(() => ({
  place: { mutate: vi.fn(), isPending: false, isSuccess: false, error: null as unknown },
  cancel: { mutate: vi.fn(), isPending: false, error: null as unknown },
  series: { setData: vi.fn() },
  fitContent: vi.fn(),
  remove: vi.fn(),
}));

vi.mock("../src/api/replay", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../src/api/replay")>()),
  usePlaceReplayOrder: () => state.place,
  useCancelReplayOrder: () => state.cancel,
}));

vi.mock("lightweight-charts", () => ({
  CandlestickSeries: {},
  createChart: () => ({
    addSeries: () => state.series,
    timeScale: () => ({ fitContent: state.fitContent }),
    remove: state.remove,
  }),
}));

function view(overrides: Partial<ReplayView> = {}): ReplayView {
  return {
    replay_id: "r1",
    status: "open",
    symbol: "BTCUSDT",
    timeframe: "1h",
    start: 1_767_225_600_000,
    end: 1_769_817_600_000,
    initial_quote: "10000",
    bar_magnifier: false,
    revealed: 3,
    total: 10,
    time: 1_767_232_800_000,
    at_end: false,
    equity: "10000",
    balances: [
      { asset: "USDT", free: "10000", locked: "0" },
      { asset: "BTC", free: "0", locked: "0" },
    ],
    open_orders: [],
    fills: 0,
    fill_rows: [],
    run_id: null,
    ...overrides,
  };
}

function renderWith(node: React.ReactNode) {
  const client = new QueryClient();
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const bars = [
  { t: 1_767_225_600_000, o: 1, h: 2, l: 0.5, c: 1.5, v: 1 },
  { t: 1_767_229_200_000, o: 1.5, h: 2, l: 1, c: 1.8, v: 1 },
];

beforeEach(() => {
  state.place.mutate.mockReset();
  state.cancel.mutate.mockReset();
  state.place.error = null;
  state.cancel.error = null;
  state.place.isSuccess = false;
  state.series.setData.mockReset();
});

describe("ReplayChart", () => {
  it("draws only the bars it is given, with their count on the element", () => {
    const { container } = renderWith(<ReplayChart bars={bars} symbol="BTCUSDT" timeframe="1h" />);
    const chart = container.querySelector(".replay-chart");
    expect(chart?.getAttribute("data-bars")).toBe("2");
    expect(chart?.getAttribute("data-last-close")).toBe("1.8");
    expect(state.series.setData).toHaveBeenLastCalledWith([
      { time: 1_767_225_600, open: 1, high: 2, low: 0.5, close: 1.5 },
      { time: 1_767_229_200, open: 1.5, high: 2, low: 1, close: 1.8 },
    ]);
  });
});

describe("ReplayControls", () => {
  it("shows the progress and calls the transport handlers", async () => {
    const user = userEvent.setup();
    const onStep = vi.fn();
    const onTogglePlay = vi.fn();
    const onSpeed = vi.fn();
    renderWith(
      <ReplayControls
        view={view()}
        playing={false}
        speed={1}
        disabled={false}
        onTogglePlay={onTogglePlay}
        onSpeed={onSpeed}
        onStep={onStep}
        onJump={vi.fn()}
      />,
    );
    expect(screen.getByTestId("replay-progress").textContent).toContain("Bar 3 of 10");
    await user.click(screen.getByRole("button", { name: "Play" }));
    await user.click(screen.getByRole("button", { name: "Step" }));
    await user.selectOptions(screen.getByRole("combobox", { name: "Speed" }), "5");
    expect(onTogglePlay).toHaveBeenCalledTimes(1);
    expect(onStep).toHaveBeenCalledTimes(1);
    expect(onSpeed).toHaveBeenCalledWith(5);
  });

  it("stops offering play and step at the last stored bar", () => {
    renderWith(
      <ReplayControls
        view={view({ revealed: 10, at_end: true })}
        playing={false}
        speed={1}
        disabled={false}
        onTogglePlay={vi.fn()}
        onSpeed={vi.fn()}
        onStep={vi.fn()}
        onJump={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Play" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Step" })).toBeDisabled();
    expect(screen.getByText("The last stored bar is revealed.")).toBeInTheDocument();
  });
});

describe("ReplayOrderForm", () => {
  const open: ReplayOrder = {
    order_id: 7,
    side: "BUY",
    type: "LIMIT",
    status: "NEW",
    price: "60000",
    orig_qty: "0.1",
    executed_qty: "0",
  };

  it("refuses a limit order without a price and places a market order without one", async () => {
    const user = userEvent.setup();
    renderWith(<ReplayOrderForm view={view()} closed={false} />);
    const form = screen.getByRole("form", { name: "Replay order" });
    await user.type(within(form).getByLabelText("Quantity"), "0.1");
    await user.click(within(form).getByRole("button", { name: "Place replay order" }));
    expect(state.place.mutate).toHaveBeenCalledWith(
      { side: "BUY", type: "MARKET", quantity: "0.1" },
      expect.anything(),
    );

    await user.selectOptions(within(form).getByLabelText("Type"), "LIMIT");
    await user.click(within(form).getByRole("button", { name: "Place replay order" }));
    expect(screen.getByRole("alert").textContent).toBe("A limit order needs a price above zero.");
  });

  it("lists the replay wallet, the equity and the fills, and cancels an open order", async () => {
    const user = userEvent.setup();
    renderWith(
      <ReplayOrderForm view={view({ open_orders: [open], fills: 1, equity: "10053.94" })} closed={false} />,
    );
    const wallet = screen.getByRole("table", { name: "Replay wallet" });
    expect(within(wallet).getByRole("row", { name: /USDT/ })).toHaveTextContent("10,000");
    expect(screen.getByTestId("replay-equity").getAttribute("data-value")).toBe("10053.94");
    expect(screen.getByTestId("replay-fills")).toHaveTextContent("1");
    await user.click(screen.getByRole("button", { name: "Cancel replay order 7" }));
    expect(state.cancel.mutate).toHaveBeenCalledWith(7);
  });

  it("disables placing and cancelling once the replay is stopped", () => {
    renderWith(<ReplayOrderForm view={view({ status: "stopped", open_orders: [open] })} closed />);
    expect(screen.getByRole("button", { name: "Place replay order" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Cancel replay order 7" })).toBeDisabled();
  });
});
