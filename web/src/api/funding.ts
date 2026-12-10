/* The Funding Rate Arbitrage bot (F28 phase B) through the preset bot routes: preview, backtest,
   start and stop. The numbers of a started bot come from the shared live-numbers read. The bot's
   own shapes are declared here, since the bot routes return them as plain objects. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { getJson, postJson } from "./client";
import { researchKeys } from "./research";
import { agentKeys } from "./agents";

export const FUNDING_ARB = "funding_arb" as const;

export interface FundingParams {
  symbol: string;
  investment: string;
  buffer_pct: string;
  leverage: number;
  entry_spread: string;
  exit_spread: string;
}

export interface FundingPreview {
  bot: typeof FUNDING_ARB;
  symbol: string;
  reference_price: string;
  rate_3d: string;
  direction: string | null;
  apr: string;
  investment: string;
  buffer: string;
  deployed: string;
  quantity: string;
  notional: string;
  leverage: number;
  entry_spread: string;
  exit_spread: string;
}

export interface FundingNumbers {
  funding_collected: string;
  basis_pnl: string;
  fees: string;
  net: string;
  apr: string;
  runtime_ms: number;
}

export interface FundingBacktest {
  state: string;
  periods: number;
  equity: string;
  liquidation_price: string;
  bot_numbers: Partial<FundingNumbers>;
}

export interface FundingStarted {
  bot_id: string;
  symbol: string;
  status: string;
  reason: string;
  investment: string;
  leverage: number;
  quantity: string;
  entry_spot: string;
  entry_mark: string;
  liquidation_price: string | null;
  spot_notional: string;
  futures_notional: string;
  funding_collected: string;
  funding_periods: number;
  bot_numbers: FundingNumbers;
}

export interface FundingPreviewBody {
  bot: typeof FUNDING_ARB;
  params: FundingParams;
  symbol: string;
  reference_price: string;
}

export interface FundingBacktestBody {
  bot: typeof FUNDING_ARB;
  params: FundingParams;
  symbol: string;
  timeframe: string;
  start: string;
  end: string;
}

export interface FundingStartBody {
  bot: typeof FUNDING_ARB;
  params: FundingParams;
}

export function usePreviewFunding() {
  return useMutation({
    mutationFn: (body: FundingPreviewBody) => postJson<FundingPreview>("/api/bots/preview", body),
  });
}

export function useBacktestFunding() {
  return useMutation({
    mutationFn: (body: FundingBacktestBody) => postJson<FundingBacktest>("/api/bots/backtest", body),
  });
}

export function useStartFunding() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: FundingStartBody) => postJson<FundingStarted>("/api/bots/start", body),
    onSettled: () =>
      Promise.all([
        client.invalidateQueries({ queryKey: researchKeys.live }),
        client.invalidateQueries({ queryKey: agentKeys.all }),
        client.invalidateQueries({ queryKey: ["bots"] }),
      ]),
  });
}

export function useStopFunding() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (botId: string) => postJson<FundingStarted>(`/api/bots/funding/${encodeURIComponent(botId)}/stop`, {}),
    onSettled: () => client.invalidateQueries({ queryKey: ["bots"] }),
  });
}

/* The state and numbers of a started bot, refreshed while it is shown. */
export function useFundingState(botId: string | null) {
  return useQuery({
    queryKey: ["bots", "funding", botId ?? ""],
    queryFn: () => getJson<{ bot_numbers: FundingNumbers; state: FundingStarted }>(`/api/bots/live/${encodeURIComponent(botId ?? "")}`),
    enabled: botId !== null,
    refetchInterval: 3000,
  });
}
