/* Server data for TWAP and VP algo orders (F26 B1). The list and the sub-orders refresh while the
   page is visible; placing and cancelling refresh the list and the wallets. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { deleteJson, getJson, postJson } from "./client";
import { useTradingRefresh } from "./trading";
import type { AlgoOrderBody } from "./types";

export type AlgoKindName = "TWAP" | "VP";
export type AlgoStatusName = "WORKING" | "FINISHED" | "CANCELLED" | "EXPIRED";

export interface AlgoOrder {
  algo_id: number;
  owner: string;
  symbol: string;
  side: string;
  kind: AlgoKindName;
  quantity: string;
  duration_s: number;
  futures: boolean;
  urgency: string | null;
  limit_price: string | null;
  reduce_only: boolean;
  position_side: string;
  start_ms: number;
  status: AlgoStatusName;
  executed: string;
  quote: string;
  children: number[];
  next_slot: number;
  last_error: string | null;
  remaining: string;
  average_price: string | null;
}

export interface AlgoSubOrder {
  order_id: number;
  symbol: string;
  side: string;
  type: string;
  status: string;
  price: string | null;
  orig_qty: string;
  executed_qty: string;
  source: string;
  source_id: number | null;
}

export const algoKeys = {
  all: ["algo-orders"] as const,
  children: (id: number) => ["algo-orders", id, "orders"] as const,
};

export function useAlgoOrders() {
  return useQuery({
    queryKey: algoKeys.all,
    queryFn: () => getJson<AlgoOrder[]>("/api/algo-orders"),
    refetchInterval: 3000,
    refetchIntervalInBackground: false,
  });
}

export function useAlgoSubOrders(algoId: number, enabled: boolean) {
  return useQuery({
    queryKey: algoKeys.children(algoId),
    queryFn: () => getJson<AlgoSubOrder[]>(`/api/algo-orders/${algoId}/orders`),
    enabled,
    refetchInterval: 3000,
    refetchIntervalInBackground: false,
  });
}

export function usePlaceAlgoOrder() {
  const client = useQueryClient();
  const refresh = useTradingRefresh();
  return useMutation({
    mutationFn: (body: AlgoOrderBody) => postJson<AlgoOrder>("/api/algo-orders", body),
    onSettled: () => Promise.all([client.invalidateQueries({ queryKey: algoKeys.all }), refresh()]),
  });
}

export function useCancelAlgoOrder() {
  const client = useQueryClient();
  const refresh = useTradingRefresh();
  return useMutation({
    mutationFn: (algoId: number) => deleteJson<AlgoOrder>(`/api/algo-orders/${algoId}`),
    onSettled: () => Promise.all([client.invalidateQueries({ queryKey: algoKeys.all }), refresh()]),
  });
}
