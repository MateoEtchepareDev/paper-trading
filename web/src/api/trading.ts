/* Server data for the trading pages. Book and trades poll every second and tickers every five,
   only while the page is visible. Orders and wallet refresh from the live event stream and on
   focus. Every write refreshes orders and wallet. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { deleteJson, getJson, postJson, putJson } from "./client";
import type {
  OrderListBody,
  Balance,
  CancelResult,
  Candle,
  Fill,
  LedgerRow,
  Market,
  Order,
  PlaceOrderBody,
  Position,
  PublicTrade,
  Settings,
  SubWallet,
  Ticker,
} from "./types";

type Param = string | number | boolean | null | undefined;

export function query(params: Record<string, Param>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") {
      search.set(key, String(value));
    }
  }
  const text = search.toString();
  return text === "" ? "" : `?${text}`;
}

export const tradingKeys = {
  tickers: (quote: string, search: string) => ["market", "tickers", quote, search] as const,
  view: (symbol: string) => ["market", symbol, "view"] as const,
  trades: (symbol: string) => ["market", symbol, "trades"] as const,
  candles: (symbol: string, timeframe: string) => ["market", symbol, "candles", timeframe] as const,
  orders: (status: string, symbol: string | null, limit: number) =>
    ["orders", status, symbol ?? "all", limit] as const,
  fills: (symbol: string | null) => ["orders", "fills", symbol ?? "all"] as const,
  positions: ["orders", "positions"] as const,
  wallet: (kind: string) => ["wallet", kind] as const,
  totalWallet: ["wallet", "total"] as const,
  subWallets: ["wallet", "sub-wallets"] as const,
  ledger: (wallet: string | null, offset: number) => ["wallet", "ledger", wallet ?? "all", offset] as const,
};

const FOCUS = { refetchOnWindowFocus: true } as const;
const VISIBLE_ONLY = { refetchIntervalInBackground: false } as const;

export function useTickers(quote: string, search: string) {
  return useQuery({
    queryKey: tradingKeys.tickers(quote, search),
    queryFn: () => getJson<Ticker[]>(`/api/markets/tickers${query({ quote, search, limit: 200 })}`),
    refetchInterval: 5000,
    ...VISIBLE_ONLY,
  });
}

export function useMarket(symbol: string) {
  return useQuery({
    queryKey: tradingKeys.view(symbol),
    queryFn: () => getJson<Market>(`/api/markets/${encodeURIComponent(symbol)}`),
    refetchInterval: 1000,
    ...VISIBLE_ONLY,
  });
}

export function useTrades(symbol: string) {
  return useQuery({
    queryKey: tradingKeys.trades(symbol),
    queryFn: () =>
      getJson<PublicTrade[]>(`/api/markets/${encodeURIComponent(symbol)}/trades${query({ limit: 50 })}`),
    refetchInterval: 1000,
    ...VISIBLE_ONLY,
  });
}

export function useCandles(symbol: string, timeframe: string) {
  return useQuery({
    queryKey: tradingKeys.candles(symbol, timeframe),
    queryFn: () =>
      getJson<Candle[]>(
        `/api/markets/${encodeURIComponent(symbol)}/candles${query({ timeframe, limit: 500 })}`,
      ),
    staleTime: 15_000,
  });
}

export function useOrders(status: "open" | "history", symbol: string | null, limit = 200) {
  return useQuery({
    queryKey: tradingKeys.orders(status, symbol, limit),
    queryFn: () => getJson<Order[]>(`/api/orders${query({ status, symbol, limit })}`),
    ...FOCUS,
  });
}

export function useFills(symbol: string | null, limit = 200) {
  return useQuery({
    queryKey: tradingKeys.fills(symbol),
    queryFn: () => getJson<Fill[]>(`/api/fills${query({ symbol, limit })}`),
    ...FOCUS,
  });
}

export function usePositions() {
  return useQuery({
    queryKey: tradingKeys.positions,
    queryFn: () => getJson<Position[]>("/api/positions"),
    ...FOCUS,
  });
}

export function useWallet(kind: "spot" | "futures" = "spot") {
  return useQuery({
    queryKey: tradingKeys.wallet(kind),
    queryFn: () => getJson<Balance[]>(`/api/wallet${query({ wallet: kind })}`),
    ...FOCUS,
  });
}

/* Spot plus every live sub-wallet, per asset, as the backend sums them. */
export function useTotalWallet() {
  return useQuery({
    queryKey: tradingKeys.totalWallet,
    queryFn: () => getJson<Balance[]>("/api/wallet/total"),
    ...FOCUS,
  });
}

export function useSubWallets() {
  return useQuery({
    queryKey: tradingKeys.subWallets,
    queryFn: () => getJson<SubWallet[]>("/api/wallet/sub-wallets"),
    ...FOCUS,
  });
}

export function useLedger(wallet: string | null, offset: number, limit = 50) {
  return useQuery({
    queryKey: tradingKeys.ledger(wallet, offset),
    queryFn: () => getJson<LedgerRow[]>(`/api/wallet/ledger${query({ wallet, limit, offset })}`),
    ...FOCUS,
  });
}

export function useSettingsData() {
  return useQuery({
    queryKey: ["settings"],
    queryFn: () => getJson<Settings>("/api/settings"),
  });
}

export function useTradingRefresh() {
  const client = useQueryClient();
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: ["orders"] }),
      client.invalidateQueries({ queryKey: ["wallet"] }),
    ]);
}

export function usePlaceOrder() {
  const refresh = useTradingRefresh();
  return useMutation({
    mutationFn: (body: PlaceOrderBody) => postJson<Order[]>("/api/orders", body),
    onSuccess: refresh,
  });
}

/* F26: a spot OTO or OTOCO list, placed as one request. */
export function usePlaceOrderList() {
  const refresh = useTradingRefresh();
  return useMutation({
    mutationFn: (body: OrderListBody) => postJson<Order[]>("/api/orders/lists", body),
    onSuccess: refresh,
  });
}

export function useCancelOrder() {
  const refresh = useTradingRefresh();
  return useMutation({
    mutationFn: (orderId: number) => deleteJson<CancelResult>(`/api/orders/${orderId}`),
    onSuccess: refresh,
  });
}

export function useCancelAll(symbol: string | null) {
  const refresh = useTradingRefresh();
  return useMutation({
    mutationFn: () => deleteJson<CancelResult>(`/api/orders${query({ symbol })}`),
    onSuccess: refresh,
  });
}

export function useTopUp() {
  const refresh = useTradingRefresh();
  return useMutation({
    mutationFn: (body: { asset: string; amount: string }) =>
      postJson<Balance[]>("/api/wallet/top-up", body),
    onSuccess: refresh,
  });
}

export function useResetWallet() {
  const refresh = useTradingRefresh();
  return useMutation({
    mutationFn: (balances: Record<string, string>) =>
      postJson<Balance[]>("/api/wallet/reset", { balances }),
    onSuccess: refresh,
  });
}

export function useSetFeeSetting() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (useBnb: boolean) => putJson<Settings>("/api/settings/fees", { use_bnb: useBnb }),
    onSuccess: (data) => client.setQueryData(["settings"], data),
  });
}
