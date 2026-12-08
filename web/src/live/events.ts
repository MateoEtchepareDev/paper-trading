import type { QueryClient, QueryKey } from "@tanstack/react-query";

import type { components } from "../api/schema";
import { agentKeys } from "../api/agents";
import { queryKeys } from "../api/queries";

export type FeedEvent = components["schemas"]["EventsOut"]["events"][number];
export type StreamState = "connecting" | "open" | "reconnecting";

export const EVENT_KINDS = [
  "order_filled",
  "order_partially_filled",
  "order_canceled",
  "order_expired",
  "order_rejected",
  "risk_stop",
  "run_started",
  "run_stopped",
  "run_failed",
  "matching_paused",
  "stream_stale",
  "stream_recovered",
  "price_alert",
  "webhook_failed",
  "agent_started",
  "agent_stopped",
  "agent_paused",
  "agent_resumed",
  "agent_wake",
  "agent_driver_silent",
  "agent_limits",
  "agent_decision",
] as const;

export const RECENT_LIMIT = 100;
export const STREAM_PATH = "/api/events/stream";

export interface LiveSnapshot {
  readonly state: StreamState;
  readonly recent: readonly FeedEvent[];
}

export type EventSourceFactory = (url: string) => EventSource;

export interface LiveStore {
  subscribe(listener: () => void): () => void;
  getSnapshot(): LiveSnapshot;
  start(): () => void;
}

export interface LiveOptions {
  queryClient: QueryClient;
  url?: string;
  open?: EventSourceFactory;
  notify?: (event: FeedEvent) => void;
}

export function queriesFor(kind: string): QueryKey[] {
  if (kind.startsWith("order_")) {
    return [queryKeys.orders, queryKeys.wallet];
  }
  if (kind.startsWith("run_") || kind === "risk_stop" || kind === "matching_paused") {
    return [queryKeys.live];
  }
  if (kind === "price_alert") {
    return [queryKeys.alerts];
  }
  if (kind.startsWith("agent_")) {
    return [agentKeys.all];
  }
  return [];
}

function isFeedEvent(value: unknown): value is FeedEvent {
  if (typeof value !== "object" || value === null) {
    return false;
  }
  const candidate = value as { id?: unknown; kind?: unknown };
  return typeof candidate.id === "number" && typeof candidate.kind === "string";
}

export function parseEvent(data: string): FeedEvent | null {
  try {
    const value: unknown = JSON.parse(data);
    return isFeedEvent(value) ? value : null;
  } catch {
    return null;
  }
}

/* One EventSource for the whole app. The browser resends Last-Event-ID on reconnect, so the
   backend resumes after the last event; ids not above the last one seen are ignored. */
export function createLiveStore(options: LiveOptions): LiveStore {
  const url = options.url ?? STREAM_PATH;
  const open: EventSourceFactory = options.open ?? ((target) => new EventSource(target));
  const listeners = new Set<() => void>();
  let snapshot: LiveSnapshot = { state: "connecting", recent: [] };
  let lastId = -1;

  const publish = (next: LiveSnapshot): void => {
    snapshot = next;
    for (const listener of listeners) {
      listener();
    }
  };

  const accept = (event: FeedEvent): void => {
    if (event.id <= lastId) {
      return;
    }
    lastId = event.id;
    publish({ state: "open", recent: [event, ...snapshot.recent].slice(0, RECENT_LIMIT) });
    for (const key of queriesFor(event.kind)) {
      void options.queryClient.invalidateQueries({ queryKey: key });
    }
    options.notify?.(event);
  };

  const onMessage = (raw: Event): void => {
    const event = parseEvent((raw as MessageEvent<string>).data);
    if (event !== null) {
      accept(event);
    }
  };

  return {
    subscribe(listener) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    getSnapshot() {
      return snapshot;
    },
    start() {
      const source = open(url);
      source.onopen = () => publish({ ...snapshot, state: "open" });
      source.onerror = () => publish({ ...snapshot, state: "reconnecting" });
      for (const kind of EVENT_KINDS) {
        source.addEventListener(kind, onMessage);
      }
      source.addEventListener("gap", () => {
        void options.queryClient.invalidateQueries();
      });
      return () => source.close();
    },
  };
}
