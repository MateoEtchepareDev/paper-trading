/* The preset bots (F21): preview, backtest and start go through the same REST routes MCP uses, so
   the web app adds no rules of its own. Running bots are the live runs labelled bot.* and the
   rebalancing sessions (driver bot.rebalance); their numbers come from /api/bots/live/{id}. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { getJson, postJson } from "./client";
import type { BotKind } from "../bots/fields";
import { researchKeys } from "./research";
import { agentKeys } from "./agents";

export interface GridPreview {
  bot: "grid";
  symbol: string;
  reference_price: string;
  levels: string[];
  quote_per_grid: string;
  profit_per_grid_gross: string;
  profit_per_grid_net: string;
  funds_needed: string;
  base_to_buy: string;
  warnings: string[];
}

export interface DcaLevel {
  index: number;
  trigger: string;
  size: string;
  cumulative_pct: string;
}

export interface DcaPreview {
  bot: "dca";
  symbol: string;
  reference_price: string;
  dca_levels: DcaLevel[];
  base_order: string;
  round_quote_max: string;
}

export interface PlannedOrder {
  symbol: string;
  side: string;
  quantity: string;
  price: string;
}

export interface RebalancePreview {
  bot: "rebalance";
  quote: string;
  investment: string;
  targets: Record<string, string>;
  trigger: string;
  interval: string;
  timeframe: string;
  orders: PlannedOrder[];
  warnings: string[];
}

/* F26 B2: the Futures Grid preview, with the leverage and the margin of each level. */
export interface FuturesGridPreview {
  bot: "futures_grid";
  symbol: string;
  reference_price: string;
  levels: string[];
  leverage: number;
  notional_per_level: string;
  margin_per_level: string;
  profit_per_grid_gross: string;
  profit_per_grid_net: string;
  initial_position: string;
  initial_margin: string;
  warnings: string[];
}

export type BotPreview = GridPreview | DcaPreview | RebalancePreview | FuturesGridPreview;

/* The bots the preset routes take: the three spot bots and the Futures Grid (F26). */
export type BotName = BotKind | "futures_grid";

export type BotNumbers = Record<string, string | number | null>;

export interface BotBacktest {
  run_id: string;
  status: string;
  symbol: string;
  timeframe: string;
  bars: number;
  warnings: string[];
  bot_numbers: BotNumbers;
}

export interface BotStart {
  run_id: string;
  symbol: string;
  label: string;
  start_quote: string;
  quote_asset: string;
  bot_numbers: BotNumbers;
}

export interface BotLiveNumbers {
  run_id: string;
  bot: string;
  bot_numbers: BotNumbers;
}

/* The live numbers of a rebalancing session: the shares are percent strings keyed by coin, and
   the benchmark is null when the session was started before its start prices were stored. */
export interface RebalanceLive {
  equity: string;
  pnl: string;
  targets: Record<string, string>;
  current: Record<string, string> | null;
  rebalances: number;
  hold_value: string | null;
  pnl_vs_hold: string | null;
}

export interface RebalanceLiveNumbers {
  run_id: string;
  bot: "rebalance";
  bot_numbers: RebalanceLive;
}

export interface PreviewBody {
  bot: BotName;
  params: Record<string, unknown>;
  symbol?: string;
  reference_price?: string;
}

export interface BacktestBody {
  bot: BotName;
  params: Record<string, unknown>;
  symbol: string;
  timeframe: string;
  start: string;
  end: string;
  initial_quote: string;
}

export interface StartBody {
  bot: BotName;
  params: Record<string, unknown>;
  symbol?: string;
  timeframe?: string;
  quote?: string;
}

export const botKeys = {
  live: (id: string) => ["bots", "live", id] as const,
};

export function useBotNumbers(runId: string, enabled: boolean) {
  return useQuery({
    queryKey: botKeys.live(runId),
    queryFn: () => getJson<BotLiveNumbers>(`/api/bots/live/${encodeURIComponent(runId)}`),
    refetchInterval: 3000,
    enabled: enabled && runId !== "",
  });
}

export function useRebalanceNumbers(sessionId: string, enabled: boolean) {
  return useQuery({
    queryKey: botKeys.live(sessionId),
    queryFn: () => getJson<RebalanceLiveNumbers>(`/api/bots/live/${encodeURIComponent(sessionId)}`),
    refetchInterval: 3000,
    enabled: enabled && sessionId !== "",
  });
}

export function usePreviewBot() {
  return useMutation({
    mutationFn: (body: PreviewBody) => postJson<BotPreview>("/api/bots/preview", body),
  });
}

export function useBacktestBot() {
  return useMutation({
    mutationFn: (body: BacktestBody) => postJson<BotBacktest>("/api/bots/backtest", body),
  });
}

export function useStartBot() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: StartBody) => postJson<BotStart>("/api/bots/start", body),
    onSettled: () =>
      Promise.all([
        client.invalidateQueries({ queryKey: researchKeys.live }),
        client.invalidateQueries({ queryKey: agentKeys.all }),
      ]),
  });
}
