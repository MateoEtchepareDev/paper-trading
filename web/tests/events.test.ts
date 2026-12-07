import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it, vi } from "vitest";

import { createLiveStore, parseEvent, queriesFor, RECENT_LIMIT } from "../src/live/events";
import { queryKeys } from "../src/api/queries";

type Listener = (event: Event) => void;

class FakeSource {
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  readonly listeners = new Map<string, Listener[]>();
  closed = false;

  addEventListener(type: string, listener: Listener): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  emit(type: string, data: string): void {
    for (const listener of this.listeners.get(type) ?? []) {
      listener({ data } as MessageEvent<string>);
    }
  }

  close(): void {
    this.closed = true;
  }
}

function setup(notify = vi.fn()) {
  const queryClient = new QueryClient();
  const invalidate = vi.spyOn(queryClient, "invalidateQueries").mockResolvedValue(undefined);
  const source = new FakeSource();
  const opened: string[] = [];
  const store = createLiveStore({
    queryClient,
    notify,
    open: (url) => {
      opened.push(url);
      return source as unknown as EventSource;
    },
  });
  store.start();
  return { store, source, opened, invalidate, notify };
}

function feed(id: number, kind: string, extra: Record<string, unknown> = {}): string {
  return JSON.stringify({
    id,
    time: 1_700_000_000_000 + id,
    kind,
    severity: "info",
    source: "paper",
    message: `event ${id}`,
    data: {},
    ...extra,
  });
}

describe("live events", () => {
  it("opens the one stream path", () => {
    const { opened } = setup();
    expect(opened).toEqual(["/api/events/stream"]);
  });

  it("adds an event, invalidates the related caches and notifies", () => {
    const { store, source, invalidate, notify } = setup();
    source.emit("order_filled", feed(1, "order_filled"));
    const snapshot = store.getSnapshot();
    expect(snapshot.recent[0]?.id).toBe(1);
    expect(snapshot.state).toBe("open");
    expect(invalidate).toHaveBeenCalledWith({ queryKey: queryKeys.orders });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: queryKeys.wallet });
    expect(notify).toHaveBeenCalledOnce();
  });

  it("never repeats an id, and skips malformed data", () => {
    const { store, source } = setup();
    source.emit("run_started", feed(5, "run_started"));
    source.emit("run_started", feed(5, "run_started"));
    source.emit("run_started", feed(4, "run_started"));
    source.emit("run_started", "not json");
    expect(store.getSnapshot().recent.map((event) => event.id)).toEqual([5]);
  });

  it("keeps only the last 100 events", () => {
    const { store, source } = setup();
    for (let id = 1; id <= RECENT_LIMIT + 5; id += 1) {
      source.emit("stream_stale", feed(id, "stream_stale"));
    }
    const recent = store.getSnapshot().recent;
    expect(recent).toHaveLength(RECENT_LIMIT);
    expect(recent[0]?.id).toBe(RECENT_LIMIT + 5);
  });

  it("shows reconnecting when the connection drops, and open again after", () => {
    const { store, source } = setup();
    source.onerror?.();
    expect(store.getSnapshot().state).toBe("reconnecting");
    source.onopen?.();
    expect(store.getSnapshot().state).toBe("open");
  });

  it("notifies subscribers on every change", () => {
    const { store, source } = setup();
    const listener = vi.fn();
    const unsubscribe = store.subscribe(listener);
    source.emit("price_alert", feed(9, "price_alert"));
    expect(listener).toHaveBeenCalledTimes(1);
    unsubscribe();
    source.emit("price_alert", feed(10, "price_alert"));
    expect(listener).toHaveBeenCalledTimes(1);
  });

  it("maps kinds to the caches they change", () => {
    expect(queriesFor("order_canceled")).toEqual([queryKeys.orders, queryKeys.wallet]);
    expect(queriesFor("run_failed")).toEqual([queryKeys.live]);
    expect(queriesFor("price_alert")).toEqual([queryKeys.alerts]);
    expect(queriesFor("stream_recovered")).toEqual([]);
  });

  it("parseEvent accepts only events with an id and a kind", () => {
    expect(parseEvent('{"id":1,"kind":"gap"}')).not.toBeNull();
    expect(parseEvent('{"kind":"gap"}')).toBeNull();
    expect(parseEvent("[]")).toBeNull();
  });
});
