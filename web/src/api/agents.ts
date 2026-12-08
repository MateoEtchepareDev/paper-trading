/* Server data for the agent pages: sessions, the journal, orders, children, the F34 report and the
   mode comparison, plus the person's controls and the model connection. Every route is the REST
   route MCP uses; the web app adds no rules of its own. Changes arrive on the live feed (agent_*
   events invalidate the "agents" keys), so the pages do not poll. */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { getJson, postJson, putJson } from "./client";
import type { components } from "./schema";
import { query } from "./trading";

type Schemas = components["schemas"];

export type AgentRow = Schemas["AgentOut"];
export type AgentStart = Schemas["StartAgentIn"];
export type AgentDecision = Schemas["DecisionOut"];
export type AgentEquity = Schemas["papertrading__adapters__inbound__rest__routes__agents__EquityOut"];
export type AgentEvent = Schemas["papertrading__adapters__inbound__rest__routes__agents__EventOut"];
export type AgentOrder = Schemas["papertrading__adapters__inbound__rest__routes__agents__OrderOut"];
export type AgentStop = Schemas["papertrading__adapters__inbound__rest__routes__agents__StopOut"];
export type PauseAll = Schemas["PauseAllOut"];
export type ModelSettings = Schemas["ModelSettingsIn"];
export type ModelView = {
  provider: string | null;
  base_url: string | null;
  model: string | null;
  context: number;
  temperature: number;
  timeout_s: number;
  max_concurrent: number;
  calls_per_day: number;
  tokens_per_day: number;
  builtin_enabled: boolean;
  api_key: "set" | "none";
  ready: boolean;
  builtin_ready: boolean;
};
export type ModelProbe =
  | { ok: true; latency_ms: number; tool_calling: boolean; context: number | null; model: string; host: string }
  | { ok: false; error: string; message: string };

/* The report and the comparison are read as the F34 API returns them. */
export interface RateBlock {
  hits: number;
  count: number;
  pct: number | null;
}
export interface Report {
  agent_id: string;
  kind: string;
  status: string;
  symbols: string[];
  timeframe: string;
  period: { start: number; end: number; days: number };
  budget: string;
  equity: { start: string; last: string | null };
  forward: Record<string, number | null>;
  decisions: {
    count: number;
    by_action: Record<string, number>;
    hit_rate_1h: RateBlock;
    hit_rate_4h: RateBlock;
    average_confidence: number | null;
    calibration: Record<string, RateBlock>;
    pending: number;
    missing: number;
  };
  baselines: {
    buy_and_hold: { return_pct: number | null; final: string } | null;
    strategy: Record<string, unknown> | null;
  };
  significance: {
    hits: number;
    trials: number;
    sign_test_p: number | null;
    excess_pct: number | null;
    noise_pct: number | null;
    inside_noise: boolean | null;
  };
  cost: {
    model_calls: number;
    tokens_in: number;
    tokens_out: number;
    thinking_ms: number;
    refusals_by_limit: Record<string, number>;
  };
  warnings: string[];
}
export interface CompareRow {
  kind: "trade" | "supervise" | "strategy" | "backtest";
  id: string;
  label: string;
  history?: boolean;
  period: { start: number; end: number };
  decisions: number | null;
  hit_rate_4h_pct: number | null;
  warnings: string[];
  [key: string]: unknown;
}
export interface Compare {
  symbol: string;
  start: number;
  end: number;
  rows: CompareRow[];
}

export type AgentFill = Schemas["papertrading__adapters__inbound__rest__routes__live__FillOut"];

export const agentKeys = {
  all: ["agents"] as const,
  list: ["agents", "list"] as const,
  one: (id: string) => ["agents", id] as const,
  journal: (id: string) => ["agents", id, "journal"] as const,
  equity: (id: string) => ["agents", id, "equity"] as const,
  events: (id: string) => ["agents", id, "events"] as const,
  orders: (id: string, status: string) => ["agents", id, "orders", status] as const,
  fills: (id: string) => ["agents", id, "fills"] as const,
  children: (id: string) => ["agents", id, "children"] as const,
  report: (id: string) => ["agents", id, "report"] as const,
  compare: (symbol: string, start: number, end: number, backtests: boolean) =>
    ["agents", "compare", symbol, start, end, backtests] as const,
  model: ["settings", "model"] as const,
};

export function useAgents() {
  return useQuery({
    queryKey: agentKeys.list,
    queryFn: () => getJson<AgentRow[]>(`/api/agents${query({ limit: 100 })}`),
  });
}

/* Every saved version of every strategy, with whether a supervisor may start it on these symbols:
   the backend's own test (the same one a start applies). cause is "" when qualified. */
export interface QualificationRow {
  name: string;
  version: number;
  qualified: boolean;
  cause: "" | "no_backtest" | "warnings" | "holdout_unchecked";
  reason: string;
  run_id: string | null;
}

export function useQualification(symbols: string[], enabled: boolean) {
  const list = symbols.join(",");
  return useQuery({
    queryKey: [...agentKeys.all, "qualification", list] as const,
    queryFn: () => getJson<QualificationRow[]>(`/api/agents/qualification${query({ symbols: list })}`),
    enabled: enabled && list !== "",
  });
}

export function useAgent(id: string) {
  return useQuery({
    queryKey: agentKeys.one(id),
    queryFn: () => getJson<AgentRow>(`/api/agents/${encodeURIComponent(id)}`),
    enabled: id !== "",
  });
}

export function useJournal(id: string) {
  return useQuery({
    queryKey: agentKeys.journal(id),
    queryFn: () => getJson<AgentDecision[]>(`/api/agents/${encodeURIComponent(id)}/journal${query({ limit: 200 })}`),
    enabled: id !== "",
  });
}

export function useAgentEquity(id: string) {
  return useQuery({
    queryKey: agentKeys.equity(id),
    queryFn: () => getJson<AgentEquity[]>(`/api/agents/${encodeURIComponent(id)}/equity`),
    enabled: id !== "",
  });
}

export function useAgentEvents(id: string) {
  return useQuery({
    queryKey: agentKeys.events(id),
    queryFn: () => getJson<AgentEvent[]>(`/api/agents/${encodeURIComponent(id)}/events`),
    enabled: id !== "",
  });
}

export function useAgentOrders(id: string, status: "open" | "history") {
  return useQuery({
    queryKey: agentKeys.orders(id, status),
    queryFn: () => getJson<AgentOrder[]>(`/api/agents/${encodeURIComponent(id)}/orders${query({ status, limit: 200 })}`),
    enabled: id !== "",
  });
}

export function useAgentFills(id: string) {
  return useQuery({
    queryKey: agentKeys.fills(id),
    queryFn: () => getJson<AgentFill[]>(`/api/agents/${encodeURIComponent(id)}/fills${query({ limit: 200 })}`),
    enabled: id !== "",
  });
}

export function useAgentChildren(id: string, enabled: boolean) {
  return useQuery({
    queryKey: agentKeys.children(id),
    queryFn: () => getJson<Schemas["LiveRunOut"][]>(`/api/agents/${encodeURIComponent(id)}/children`),
    enabled: enabled && id !== "",
  });
}

export function useAgentReport(id: string) {
  return useQuery({
    queryKey: agentKeys.report(id),
    queryFn: () => getJson<Report>(`/api/agents/${encodeURIComponent(id)}/report`),
    enabled: id !== "",
  });
}

export function useCompareModes(symbol: string, start: number, end: number, backtests: boolean, enabled: boolean) {
  return useQuery({
    queryKey: agentKeys.compare(symbol, start, end, backtests),
    queryFn: () =>
      getJson<Compare>(`/api/compare/modes${query({ symbol, start, end, include_backtests: backtests })}`),
    enabled,
  });
}

function useAgentChange<A, R>(run: (args: A) => Promise<R>) {
  const client = useQueryClient();
  return useMutation<R, Error, A>({
    mutationFn: run,
    onSettled: () => client.invalidateQueries({ queryKey: agentKeys.all }),
  });
}

export function useStartAgent() {
  return useAgentChange((body: AgentStart) => postJson<AgentRow>("/api/agents", body));
}

export function usePauseAgent(id: string) {
  return useAgentChange(() => postJson<AgentRow>(`/api/agents/${encodeURIComponent(id)}/pause`, {}));
}

export function useResumeAgent(id: string) {
  return useAgentChange(() => postJson<AgentRow>(`/api/agents/${encodeURIComponent(id)}/resume`, {}));
}

export function useStopAgent(id: string) {
  return useAgentChange((close: boolean) =>
    postJson<AgentStop>(`/api/agents/${encodeURIComponent(id)}/stop`, { close }),
  );
}

export function usePauseAll() {
  return useAgentChange(() => postJson<PauseAll>("/api/agents/pause-all", {}));
}

export function useLoosenLimits(id: string) {
  return useAgentChange((limits: Record<string, string>) =>
    putJson<AgentRow>(`/api/agents/${encodeURIComponent(id)}/limits`, { limits }),
  );
}

export function useModelSettings() {
  return useQuery({
    queryKey: agentKeys.model,
    queryFn: () => getJson<ModelView>("/api/settings/model"),
  });
}

export function useSaveModel() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: ModelSettings) => putJson<ModelView>("/api/settings/model", body),
    onSuccess: (view) => client.setQueryData(agentKeys.model, view),
  });
}

export function useTestModel() {
  return useMutation({
    mutationFn: () => postJson<ModelProbe>("/api/settings/model/test", {}),
  });
}
