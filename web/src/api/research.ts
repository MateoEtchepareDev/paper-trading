/* Server data for the research pages: strategies, runs, compare, live runs and stored data. Runs
   that are queued or running are polled once a second; everything else refreshes on demand. The
   web app calls the same REST routes as MCP, so the rules and errors are the same. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { getJson, postJson } from "./client";
import { query } from "./trading";
import type { components } from "./schema";

type Schemas = components["schemas"];

export type StrategySummary = Schemas["StrategySummaryOut"];
export type StrategyVersion = Schemas["StrategyVersionOut"];
export type StrategyDetail = Schemas["StrategyDetailOut"];
export type Validation = Schemas["ValidationOut"];
export type RunRow = Schemas["RunRowOut"];
export type RunList = Schemas["RunListOut"];
export type Run = Schemas["RunOut"];
export type Metrics = Schemas["Metrics"];
export type Compare = Schemas["CompareOut"];
export type Difference = Schemas["DifferenceOut"];
export type Report = Schemas["ReportOut"];
export type Guard = Schemas["GuardOut"];
export type Notice = Schemas["NoticeOut"];
export type TradeStats = Schemas["TradeStats"];
export type MonthReturn = Schemas["MonthReturn"];
export type YearReturn = Schemas["YearReturn"];
export type CompareRow = Schemas["CompareRowOut"];
export type RoundTrip = Schemas["RoundTrip"];
export type EquityPoint = Schemas["EquityPoint"];
export type LiveRun = Schemas["LiveRunOut"];
export type LiveEvent = Schemas["papertrading__adapters__inbound__rest__routes__live__EventOut"];
export type LiveFill = Schemas["papertrading__adapters__inbound__rest__routes__live__FillOut"];
export type LiveOrder = Schemas["papertrading__adapters__inbound__rest__routes__live__OrderOut"];
export type Dataset = Schemas["DatasetOut"];
export type Download = Schemas["DownloadOut"];
export type StoredCandles = Schemas["StoredCandlesOut"];
export type Holdout = Schemas["HoldoutOut"];
export type RunInput = Schemas["RunIn"];
export type StartLiveInput = Schemas["StartLiveIn"];
export type ValidateInput = Schemas["ValidateIn"];

export interface RunFilters {
  symbol?: string;
  timeframe?: string;
  strategy?: string;
  status?: string;
  minRoundTrips?: number;
  sort: string;
  descending: boolean;
  limit: number;
  offset: number;
}

export const researchKeys = {
  strategies: ["research", "strategies"] as const,
  versions: (name: string) => ["research", "strategies", name] as const,
  version: (name: string, version: number) => ["research", "strategy", name, version] as const,
  runs: (filters: RunFilters) => ["research", "runs", filters] as const,
  run: (id: string) => ["research", "run", id] as const,
  runPart: (id: string, part: string) => ["research", "run", id, part] as const,
  compare: (ids: string[]) => ["research", "compare", ids] as const,
  live: ["research", "live"] as const,
  liveRun: (id: string) => ["research", "live", id] as const,
  liveEquity: (id: string) => ["research", "live", id, "equity"] as const,
  liveEvents: (id: string) => ["research", "live", id, "events"] as const,
  data: ["research", "data"] as const,
  candles: (symbol: string, timeframe: string, start: string, end: string) =>
    ["research", "candles", symbol, timeframe, start, end] as const,
};

const isLive = (status: string | undefined) => status === "queued" || status === "running";

export function useStrategies() {
  return useQuery({
    queryKey: researchKeys.strategies,
    queryFn: () => getJson<StrategySummary[]>("/api/strategies"),
  });
}

export function useStrategyVersions(name: string) {
  return useQuery({
    queryKey: researchKeys.versions(name),
    queryFn: () => getJson<StrategyVersion[]>(`/api/strategies/${encodeURIComponent(name)}`),
  });
}

export function useStrategyVersion(name: string, version: number) {
  return useQuery({
    queryKey: researchKeys.version(name, version),
    queryFn: () =>
      getJson<StrategyDetail>(`/api/strategies/${encodeURIComponent(name)}/${version}`),
  });
}

export function useValidateStrategy() {
  return useMutation({
    mutationFn: (body: ValidateInput) => postJson<Validation>("/api/strategies/validate", body),
  });
}

export function useRuns(filters: RunFilters) {
  return useQuery({
    queryKey: researchKeys.runs(filters),
    queryFn: () =>
      getJson<RunList>(
        `/api/runs${query({
          symbol: filters.symbol,
          timeframe: filters.timeframe,
          strategy: filters.strategy,
          status: filters.status,
          min_round_trips: filters.minRoundTrips,
          sort: filters.sort,
          descending: filters.descending,
          limit: filters.limit,
          offset: filters.offset,
        })}`,
      ),
    placeholderData: (previous) => previous,
  });
}

/* The report exists once the run is done; it is fetched again when the status changes. */
export function useReport(id: string, status: string | undefined) {
  return useQuery({
    queryKey: [...researchKeys.run(id), "report", status],
    queryFn: () => getJson<Report>(`/api/runs/${encodeURIComponent(id)}/report`),
    enabled: id !== "" && status === "done",
  });
}

export function useRun(id: string) {
  return useQuery({
    queryKey: researchKeys.run(id),
    queryFn: () => getJson<Run>(`/api/runs/${encodeURIComponent(id)}`),
    refetchInterval: (q) => (isLive(q.state.data?.status) ? 1000 : false),
  });
}

export interface Page<T> {
  total: number;
  items: T[];
}

export function useRunPart<T>(
  id: string,
  part: "trades" | "orders" | "fills" | "logs",
  offset: number,
  limit = 50,
) {
  return useQuery({
    queryKey: [...researchKeys.runPart(id, part), offset, limit],
    queryFn: () =>
      getJson<Page<T>>(`/api/runs/${encodeURIComponent(id)}/${part}${query({ offset, limit })}`),
    enabled: id !== "",
  });
}

export function equityQuery(id: string) {
  return {
    queryKey: [...researchKeys.runPart(id, "equity"), 0],
    queryFn: () =>
      getJson<{ total: number; points: EquityPoint[]; benchmark: EquityPoint[] }>(
        `/api/runs/${encodeURIComponent(id)}/equity${query({ points: 1000 })}`,
      ),
  };
}

export function useRunEquity(id: string) {
  return useQuery({ ...equityQuery(id), enabled: id !== "" });
}

export function useCompare(ids: string[]) {
  return useQuery({
    queryKey: researchKeys.compare(ids),
    queryFn: () => getJson<Compare>(`/api/runs/compare${query({ ids: ids.join(",") })}`),
    enabled: ids.length >= 2,
  });
}

export function useStartRun() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: RunInput) => postJson<Run>("/api/runs", body),
    onSuccess: () => client.invalidateQueries({ queryKey: ["research", "runs"] }),
  });
}

export function useHoldoutCheck() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      postJson<Holdout>(`/api/runs/${encodeURIComponent(id)}/holdout`, {}),
    onSuccess: (_, id) => client.invalidateQueries({ queryKey: researchKeys.run(id) }),
  });
}

export function useLiveRuns() {
  return useQuery({
    queryKey: researchKeys.live,
    queryFn: () => getJson<LiveRun[]>("/api/live"),
    refetchInterval: 2000,
  });
}

export function useLiveRun(id: string) {
  return useQuery({
    queryKey: researchKeys.liveRun(id),
    queryFn: () => getJson<LiveRun>(`/api/live/${encodeURIComponent(id)}`),
    refetchInterval: 2000,
  });
}

export function useLiveEquity(id: string) {
  return useQuery({
    queryKey: researchKeys.liveEquity(id),
    queryFn: () => getJson<EquityPoint[]>(`/api/live/${encodeURIComponent(id)}/equity`),
    refetchInterval: 5000,
  });
}

export function useLiveEvents(id: string) {
  return useQuery({
    queryKey: researchKeys.liveEvents(id),
    queryFn: () => getJson<LiveEvent[]>(`/api/live/${encodeURIComponent(id)}/events`),
    refetchInterval: 3000,
  });
}

export function useLiveFills(id: string) {
  return useQuery({
    queryKey: [...researchKeys.liveRun(id), "fills"],
    queryFn: () => getJson<LiveFill[]>(`/api/live/${encodeURIComponent(id)}/fills`),
    refetchInterval: 2000,
  });
}

export function useLiveOrders(id: string) {
  return useQuery({
    queryKey: [...researchKeys.liveRun(id), "orders"],
    queryFn: () => getJson<LiveOrder[]>(`/api/live/${encodeURIComponent(id)}/orders`),
    refetchInterval: 2000,
  });
}

export function useStartLive() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: StartLiveInput) => postJson<LiveRun>("/api/live", body),
    onSuccess: () => client.invalidateQueries({ queryKey: researchKeys.live }),
  });
}

export function useStopLive() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (args: { id: string; close: boolean }) =>
      postJson<{ run: LiveRun }>(`/api/live/${encodeURIComponent(args.id)}/stop`, {
        close: args.close,
      }),
    onSuccess: () => client.invalidateQueries({ queryKey: researchKeys.live }),
  });
}

export function useDatasets() {
  return useQuery({
    queryKey: researchKeys.data,
    queryFn: () => getJson<Dataset[]>("/api/data"),
  });
}

export function useDownload() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["DownloadIn"]) => postJson<Download>("/api/data/download", body),
    onSuccess: async () => {
      await client.invalidateQueries({ queryKey: researchKeys.data });
      await client.refetchQueries({ queryKey: researchKeys.data, type: "all" });
    },
  });
}

export function useStoredCandles(symbol: string, timeframe: string, start: string, end: string) {
  return useQuery({
    queryKey: researchKeys.candles(symbol, timeframe, start, end),
    queryFn: () =>
      getJson<StoredCandles>(
        `/api/data/candles${query({ symbol, timeframe, start, end })}`,
      ),
    enabled: symbol !== "" && start !== "" && end !== "",
  });
}


export type SymbolRow = Schemas["SymbolOut"];
export type AddSymbolBody = Schemas["AddSymbolIn"];

export function useSymbols(assetClass?: string) {
  return useQuery({
    queryKey: ["research", "symbols", assetClass ?? "all"] as const,
    queryFn: () => getJson<SymbolRow[]>(`/api/symbols${query({ asset_class: assetClass })}`),
  });
}

export function useAddSymbol() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: AddSymbolBody) => postJson<SymbolRow>("/api/symbols", body),
    onSuccess: () => client.invalidateQueries({ queryKey: ["research", "symbols"] }),
  });
}
