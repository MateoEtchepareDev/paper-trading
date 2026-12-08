/* Parameter sweeps (F22): the same REST routes MCP uses. The form posts the grid, the page polls
   a running sweep once a second and reads the table, heatmap and warnings from the view. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { getJson, postJson } from "./client";

export type SweepStatus = "running" | "done" | "cancelled" | "failed";

export interface SweepBrief {
  sweep_id: string;
  status: SweepStatus;
  strategy: string | null;
  strategy_version: number | null;
  symbol: string;
  timeframe: string;
  attempts: number;
  combinations: number;
  created: number;
  finished: number | null;
}

export interface SweepStart extends SweepBrief {
  run_ids: string[];
}

export interface SweepList {
  sweeps: SweepBrief[];
}

export interface SweepProgress {
  total: number;
  queued: number;
  running: number;
  done: number;
  failed: number;
  cancelled: number;
}

export interface SweepRowView {
  run_id: string;
  status: string;
  params: Record<string, unknown>;
  score: number | null;
  total_return_pct: number | null;
  warnings: string[];
  error: string | null;
  rank: number | null;
}

export interface SweepHeatmap {
  x: { name: string; values: unknown[] };
  y: { name: string; values: unknown[] } | null;
  metric: string;
  cells: (number | null)[][];
  /* The run behind each cell's value; absent in older views. */
  run_ids?: (string | null)[][];
}

export interface SweepNotice {
  code: string;
  message: string;
}

export interface SweepView {
  sweep_id: string;
  status: SweepStatus;
  strategy: string | null;
  strategy_version: number | null;
  symbol: string;
  timeframe: string;
  axes: Record<string, unknown[]>;
  attempts: number;
  metric: string;
  progress: SweepProgress;
  best: SweepRowView | null;
  table: SweepRowView[];
  heatmap: SweepHeatmap;
  warnings: SweepNotice[];
  deflated_sharpe: number | null;
  error: { code: string; message: string } | null;
}

export interface SweepBody {
  symbol: string;
  timeframe: string;
  start: number;
  end: number;
  strategy: string;
  params: Record<string, unknown>;
  grid: Record<string, unknown>;
  initial_quote: number;
  seed: number;
}

export interface SweepFilters {
  x: string | null;
  y: string | null;
  metric: string;
}

export const sweepKeys = {
  list: ["sweeps", "list"] as const,
  view: (id: string, filters: SweepFilters) => ["sweeps", id, filters] as const,
};

export function useSweeps() {
  return useQuery({
    queryKey: sweepKeys.list,
    queryFn: () => getJson<SweepList>("/api/sweeps"),
  });
}

/* The query string carries the heatmap axes and the ranking metric. While the sweep runs, the
   view refreshes every second; afterwards it is read once. */
export function sweepPath(id: string, filters: SweepFilters): string {
  const params = new URLSearchParams({ metric: filters.metric });
  if (filters.x) params.set("x", filters.x);
  if (filters.y) params.set("y", filters.y);
  return `/api/sweeps/${encodeURIComponent(id)}?${params.toString()}`;
}

export function useSweep(id: string, filters: SweepFilters) {
  return useQuery({
    queryKey: sweepKeys.view(id, filters),
    queryFn: () => getJson<SweepView>(sweepPath(id, filters)),
    refetchInterval: (query) => (query.state.data?.status === "running" ? 1000 : false),
    enabled: id !== "",
  });
}

export function useStartSweep() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: SweepBody) => postJson<SweepStart>("/api/sweeps", body),
    onSettled: () => client.invalidateQueries({ queryKey: sweepKeys.list }),
  });
}

export function useCancelSweep(id: string) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: () => postJson<SweepBrief>(`/api/sweeps/${encodeURIComponent(id)}/cancel`, {}),
    onSettled: () => client.invalidateQueries({ queryKey: ["sweeps", id] }),
  });
}
