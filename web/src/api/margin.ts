/* Server data for the margin account (F28). The account, its open orders and history refresh while
   the page is visible; every write refreshes the account, the orders and the spot wallet. The
   margin endpoints return plain objects, so their shapes are declared here. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { deleteJson, getJson, postJson } from "./client";
import { query, useTradingRefresh } from "./trading";
import type { CancelResult, Order, PlaceOrderBody } from "./types";

/* The spot fields of a margin order; the market and the futures-only fields are set here. */
export type MarginOrderBody = Pick<PlaceOrderBody, "symbol" | "side" | "type" | "quantity" | "price">;

export type MarginMode = "CROSS" | "ISOLATED";
export type MarginStatus = "ok" | "margin_call" | "liquidation";

export interface MarginLoan {
  principal: string;
  interest: string;
}

export interface MarginTrigger {
  margin_call: string | null;
  liquidation: string | null;
}

export interface MarginClosed {
  owner: string;
  open: false;
  mode: MarginMode;
}

export interface MarginOpen {
  owner: string;
  open: true;
  mode: MarginMode;
  symbol: string | null;
  leverage: number;
  status: MarginStatus;
  level: string | null;
  margin_call_level: string;
  liquidation_level: string;
  hourly_rate: string;
  liquidation_fee: string;
  collateral: Record<string, string>;
  loans: Record<string, MarginLoan>;
  interest_charged: string;
  min_level: string | null;
  liquidations: number;
  bad_debt: string;
  max_borrowable: Record<string, string | null>;
  trigger_prices: Record<string, MarginTrigger>;
}

export type MarginAccount = MarginClosed | MarginOpen;

export interface MarginTarget {
  mode: MarginMode;
  symbol: string;
}

export interface MarginBody {
  asset: string;
  amount: string;
  mode: MarginMode;
  symbol?: string;
  leverage?: number;
}

export interface MarginTransferBody extends MarginBody {
  to_margin: boolean;
}

export const marginKeys = {
  account: (target: MarginTarget) => ["margin", "account", target.mode, target.symbol] as const,
  orders: (status: string, symbol: string) => ["margin", "orders", status, symbol] as const,
};

const VISIBLE_ONLY = { refetchIntervalInBackground: false } as const;

/* The cross account has no symbol; an isolated account is keyed by its USDT pair. */
function accountPath(target: MarginTarget): string {
  return `/api/margin${query({ mode: target.mode, symbol: target.mode === "ISOLATED" ? target.symbol : null })}`;
}

export function useMarginAccount(target: MarginTarget) {
  return useQuery({
    queryKey: marginKeys.account(target),
    queryFn: () => getJson<MarginAccount>(accountPath(target)),
    refetchInterval: 2000,
    ...VISIBLE_ONLY,
  });
}

export function useMarginOrders(status: "open" | "history", symbol: string | null) {
  return useQuery({
    queryKey: marginKeys.orders(status, symbol ?? "all"),
    queryFn: () => getJson<Order[]>(`/api/orders${query({ market: "margin", status, symbol, limit: 200 })}`),
    refetchInterval: 2000,
    ...VISIBLE_ONLY,
  });
}

/* Every margin write refreshes the margin reads and the trading reads (orders and wallets). */
function useMarginRefresh() {
  const client = useQueryClient();
  const refresh = useTradingRefresh();
  return () => {
    void client.invalidateQueries({ queryKey: ["margin"] });
    return refresh();
  };
}

export function useBorrow() {
  const refresh = useMarginRefresh();
  return useMutation({
    mutationFn: (body: MarginBody) => postJson<MarginAccount>("/api/margin/borrow", body),
    onSuccess: refresh,
  });
}

export function useRepay() {
  const refresh = useMarginRefresh();
  return useMutation({
    mutationFn: (body: MarginBody) => postJson<MarginAccount>("/api/margin/repay", body),
    onSuccess: refresh,
  });
}

export function useMarginTransfer() {
  const refresh = useMarginRefresh();
  return useMutation({
    mutationFn: (body: MarginTransferBody) => postJson<MarginAccount>("/api/margin/transfer", body),
    onSuccess: refresh,
  });
}

/* A margin order is an order with market "margin": it borrows the shortfall before it rests. */
export function usePlaceMarginOrder() {
  const refresh = useMarginRefresh();
  return useMutation({
    mutationFn: (body: MarginOrderBody) =>
      postJson<Order[]>("/api/orders", { ...body, market: "margin", position_side: "BOTH", reduce_only: false }),
    onSuccess: refresh,
  });
}

export function useCancelMarginOrder() {
  const refresh = useMarginRefresh();
  return useMutation({
    mutationFn: (orderId: number) => deleteJson<CancelResult>(`/api/orders/${orderId}?market=margin`),
    onSuccess: refresh,
  });
}
