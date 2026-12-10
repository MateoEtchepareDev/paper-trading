/* Server data for the Futures page and its settings (F25). Positions, open orders, the account and
   the live settings refresh while the page is visible. Writes refresh the orders, the wallets and
   the futures reads. The brackets are read by everyone and saved by the person (admin). */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { deleteJson, getJson, postJson, putJson } from "./client";
import { query, useTradingRefresh } from "./trading";
import type { CancelResult, FuturesPosition, Market, Order, PlaceOrderBody } from "./types";

export interface LiveFutures {
  symbol: string;
  leverage: number;
  margin_mode: "CROSS" | "ISOLATED";
  position_mode: "ONE_WAY" | "HEDGE";
  trigger_price_type: "LAST" | "MARK";
  bracket_max_leverage: number;
  notional: string;
}

export interface LiveFuturesBody {
  leverage?: number;
  margin_mode?: string;
  position_mode?: string;
  trigger_price_type?: string;
}

export interface FuturesAccount {
  asset: string;
  wallet_balance: string;
  available: string;
  margin_used: string;
  unrealised_pnl: string;
  margin_ratio: string;
}

export interface FuturesMark {
  symbol: string;
  mark: string | null;
  index: string | null;
  funding_rate: string | null;
  next_funding_time: number;
}

export interface FundingRow {
  time: number;
  symbol: string;
  rate: string;
  mark: string;
  amount: string;
}

export interface BracketTier {
  floor: string;
  cap: string | null;
  max_leverage: number;
  mmr: string;
  cum: string;
}

export interface BracketTable {
  symbol: string;
  source: "symbol" | "generic";
  approximate: boolean;
  tiers: BracketTier[];
}

export interface BracketView {
  version: number;
  generic: BracketTable;
  symbols: BracketTable[];
}

/* A tier as the editor sends it. cum is left null: the backend derives it from the floors and the
   rates, so an edited floor never leaves a stale cum behind. */
export interface BracketTierBody {
  floor: string;
  cap: string | null;
  max_leverage: number | string;
  mmr: string;
  cum: null;
}

export interface FuturesTransfer {
  asset: string;
  amount: string;
  from: "spot" | "futures";
  to: "spot" | "futures";
}

export const futuresKeys = {
  positions: (symbol: string | null) => ["orders", "futures", "positions", symbol ?? "all"] as const,
  orders: (status: string, symbol: string | null) => ["orders", "futures", status, symbol ?? "all"] as const,
  live: (symbol: string) => ["futures", "live", symbol] as const,
  account: ["futures", "account"] as const,
  mark: (symbol: string) => ["futures", "mark", symbol] as const,
  funding: (symbol: string | null) => ["futures", "funding", symbol ?? "all"] as const,
  book: (symbol: string) => ["futures", "book", symbol] as const,
  brackets: ["futures", "brackets"] as const,
  bracket: (symbol: string) => ["futures", "brackets", symbol] as const,
};

const VISIBLE_ONLY = { refetchIntervalInBackground: false } as const;

export function useFuturesPositions(symbol: string | null) {
  return useQuery({
    queryKey: futuresKeys.positions(symbol),
    queryFn: () => getJson<FuturesPosition[]>(`/api/positions${query({ market: "futures", symbol })}`),
    refetchInterval: 2000,
    ...VISIBLE_ONLY,
  });
}

export function useFuturesOrders(status: "open" | "history", symbol: string | null) {
  return useQuery({
    queryKey: futuresKeys.orders(status, symbol),
    queryFn: () => getJson<Order[]>(`/api/orders${query({ market: "futures", status, symbol, limit: 200 })}`),
    refetchInterval: 2000,
    ...VISIBLE_ONLY,
  });
}

export function useFuturesLive(symbol: string) {
  return useQuery({
    queryKey: futuresKeys.live(symbol),
    queryFn: () => getJson<LiveFutures>(`/api/futures/live/${encodeURIComponent(symbol)}`),
    refetchInterval: 2000,
    ...VISIBLE_ONLY,
  });
}

export function useFuturesAccount() {
  return useQuery({
    queryKey: futuresKeys.account,
    queryFn: () => getJson<FuturesAccount>("/api/futures/account"),
    refetchInterval: 2000,
    ...VISIBLE_ONLY,
  });
}

export function useFuturesMark(symbol: string) {
  return useQuery({
    queryKey: futuresKeys.mark(symbol),
    queryFn: () => getJson<FuturesMark>(`/api/futures/mark/${encodeURIComponent(symbol)}`),
    refetchInterval: 2000,
    ...VISIBLE_ONLY,
  });
}

export function useFuturesFunding(symbol: string | null) {
  return useQuery({
    queryKey: futuresKeys.funding(symbol),
    queryFn: () => getJson<FundingRow[]>(`/api/futures/funding${query({ symbol })}`),
    refetchInterval: 8000,
    ...VISIBLE_ONLY,
  });
}

/* The futures order book and its stream state (the rules are the symbol's, as on spot). */
export function useFuturesMarket(symbol: string) {
  return useQuery({
    queryKey: futuresKeys.book(symbol),
    queryFn: () => getJson<Market>(`/api/markets/${encodeURIComponent(symbol)}${query({ market: "futures" })}`),
    refetchInterval: 1000,
    ...VISIBLE_ONLY,
  });
}

export function useSetFuturesLive(symbol: string) {
  const client = useQueryClient();
  const refresh = useFuturesRefresh();
  return useMutation({
    mutationFn: (body: LiveFuturesBody) =>
      putJson<LiveFutures>(`/api/futures/live/${encodeURIComponent(symbol)}`, body),
    onSuccess: (data) => {
      client.setQueryData(futuresKeys.live(symbol), data);
      void refresh();
    },
  });
}

export function useBrackets() {
  return useQuery({
    queryKey: futuresKeys.brackets,
    queryFn: () => getJson<BracketView>("/api/futures/brackets"),
  });
}

export function useSaveBracket(symbol: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (tiers: BracketTierBody[]) =>
      putJson<BracketTable>(`/api/futures/brackets/${encodeURIComponent(symbol)}`, { tiers }),
    onSuccess: () => {
      void client.invalidateQueries({ queryKey: futuresKeys.brackets });
    },
  });
}

export function usePlaceFuturesOrder() {
  const refresh = useFuturesRefresh();
  return useMutation({
    mutationFn: (body: PlaceOrderBody) => postJson<Order[]>("/api/orders", body),
    onSuccess: refresh,
  });
}

export function useCancelFuturesOrder() {
  const refresh = useFuturesRefresh();
  return useMutation({
    mutationFn: (orderId: number) => deleteJson<CancelResult>(`/api/orders/${orderId}?market=futures`),
    onSuccess: refresh,
  });
}

export function useFuturesTransfer() {
  const refresh = useFuturesRefresh();
  return useMutation({
    mutationFn: (body: FuturesTransfer) => postJson<unknown>("/api/wallet/transfer", toWire(body)),
    onSuccess: refresh,
  });
}

/* The trading reads, plus the futures reads that a write can change. */
function useFuturesRefresh() {
  const client = useQueryClient();
  const refresh = useTradingRefresh();
  return () => {
    void client.invalidateQueries({ queryKey: ["futures"] });
    return refresh();
  };
}

/* The backend names the source wallet "from" (an alias in its schema). */
function toWire(body: FuturesTransfer): Record<string, string> {
  return { asset: body.asset, amount: body.amount, from: body.from, to: body.to };
}
