/* Bar replay (F27) on the server: a session's cursor, replay wallet, open orders and equity. Every
   write returns the session as it is after the call, and the page keeps it in the query cache. The
   responses are typed here because the generated schema leaves them as open objects. */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { getJson, postJson, deleteJson } from "./client";
import { query } from "./trading";
import type { Decimal } from "../money/decimal";

export interface ReplayBalance {
  asset: string;
  free: Decimal;
  locked: Decimal;
}

export interface ReplayOrder {
  order_id: number;
  side: "BUY" | "SELL";
  type: string;
  status: string;
  price: Decimal | null;
  orig_qty: Decimal;
  executed_qty: Decimal;
}

export interface ReplayFill {
  time: number;
  side: "BUY" | "SELL";
  quantity: Decimal;
  price: Decimal;
  fee: Decimal;
  fee_asset: string;
  order_id: number;
  trade_id: number;
}

export interface ReplayFills {
  replay_id: string;
  revealed: number;
  time: number | null;
  fills: ReplayFill[];
}

export interface ReplayView {
  replay_id: string;
  status: "open" | "stopped";
  symbol: string;
  timeframe: string;
  start: number;
  end: number;
  initial_quote: Decimal;
  bar_magnifier: boolean;
  revealed: number;
  total: number;
  time: number | null;
  at_end: boolean;
  equity: Decimal | null;
  balances: ReplayBalance[];
  open_orders: ReplayOrder[];
  fills: number;
  fill_rows: ReplayFill[];
  run_id: string | null;
}

export interface ReplayBar {
  t: number;
  o: number;
  h: number;
  l: number;
  c: number;
  v: number;
}

export interface ReplayBars {
  replay: ReplayView;
  bars: ReplayBar[];
  indicators: Record<string, number | null>;
}

export interface ReplayPlaced {
  replay: ReplayView;
  order: ReplayOrder;
}

export interface ReplayRun {
  run_id: string;
  kind: string;
  total_return_pct?: number;
  final_equity?: Decimal;
  fees_paid?: Decimal;
  max_drawdown_pct?: number;
  trades?: number;
}

export interface ReplayStopped {
  replay: ReplayView;
  run: ReplayRun;
}

export interface StartReplayBody {
  symbol: string;
  timeframe: string;
  start: number;
  end: number;
  initial_quote: number;
  at?: number;
  bar_magnifier: boolean;
}

export interface PlaceReplayBody {
  side: "BUY" | "SELL";
  type: "MARKET" | "LIMIT";
  quantity: Decimal;
  price?: Decimal;
}

export const replayKeys = {
  session: (id: string) => ["replay", id] as const,
  bars: (id: string, revealed: number) => ["replay", id, "bars", revealed] as const,
  fills: (id: string, revealed: number) => ["replay", id, "fills", revealed] as const,
};

/* The session's state, read once on load (for a reload) and then kept by the mutations below. */
export function useReplaySession(id: string | null) {
  return useQuery({
    queryKey: replayKeys.session(id ?? ""),
    queryFn: () => getJson<ReplayView>(`/api/replay/${encodeURIComponent(id ?? "")}`),
    enabled: id !== null,
    retry: false,
  });
}

/* The revealed bars: the last 200 up to the cursor. The key includes the cursor, so each reveal
   fetches again and nothing past the cursor is ever requested. */
export function useReplayBars(id: string, revealed: number) {
  return useQuery({
    queryKey: replayKeys.bars(id, revealed),
    queryFn: () => getJson<ReplayBars>(`/api/replay/${encodeURIComponent(id)}/bars${query({ limit: 200 })}`),
    enabled: revealed > 0,
    placeholderData: keepPreviousData,
  });
}

/* The fills up to the cursor, read from the server each time the cursor moves. */
export function useReplayFills(id: string, revealed: number) {
  return useQuery({
    queryKey: replayKeys.fills(id, revealed),
    queryFn: () => getJson<ReplayFills>(`/api/replay/${encodeURIComponent(id)}/fills`),
    enabled: revealed > 0,
    placeholderData: keepPreviousData,
  });
}

export function useStartReplay() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: StartReplayBody) => postJson<ReplayView>("/api/replay", body),
    onSuccess: (view) => {
      client.setQueryData(replayKeys.session(view.replay_id), view);
    },
  });
}

function useSessionMutation<TIn, TOut>(
  id: string,
  send: (input: TIn) => Promise<TOut>,
  viewOf: (out: TOut) => ReplayView,
) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: send,
    onSuccess: (out) => {
      client.setQueryData(replayKeys.session(id), viewOf(out));
    },
  });
}

export function useStepReplay(id: string) {
  return useSessionMutation(
    id,
    (count: number) => postJson<ReplayView>(`/api/replay/${encodeURIComponent(id)}/step`, { n: count }),
    (view) => view,
  );
}

export function useJumpReplay(id: string) {
  return useSessionMutation(
    id,
    (time: number) => postJson<ReplayView>(`/api/replay/${encodeURIComponent(id)}/jump`, { time }),
    (view) => view,
  );
}

export function usePlaceReplayOrder(id: string) {
  return useSessionMutation(
    id,
    (body: PlaceReplayBody) => postJson<ReplayPlaced>(`/api/replay/${encodeURIComponent(id)}/orders`, body),
    (out) => out.replay,
  );
}

export function useCancelReplayOrder(id: string) {
  return useSessionMutation(
    id,
    (orderId: number) =>
      deleteJson<ReplayView>(`/api/replay/${encodeURIComponent(id)}/orders/${orderId}`),
    (view) => view,
  );
}

export function useStopReplay(id: string) {
  return useSessionMutation(
    id,
    () => postJson<ReplayStopped>(`/api/replay/${encodeURIComponent(id)}/stop`, {}),
    (out) => out.replay,
  );
}
