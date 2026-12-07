import { QueryClient } from "@tanstack/react-query";
import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { createMemoryRouter } from "react-router";

import { App } from "../src/App";
import { i18n } from "../src/i18n";
import { createLiveStore, type LiveStore } from "../src/live/events";
import { routes } from "../src/routes";

class FakeSource {
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private readonly listeners = new Map<string, (event: Event) => void>();

  addEventListener(type: string, listener: (event: Event) => void): void {
    this.listeners.set(type, listener);
  }

  emit(type: string, data: string): void {
    this.listeners.get(type)?.({ data } as MessageEvent<string>);
  }

  close(): void {}
}

function stubSettings(admin: boolean): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json({ admin, holdout_pct: 0 })),
  );
}

function renderApp(path = "/") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const source = new FakeSource();
  const live: LiveStore = createLiveStore({
    queryClient,
    open: () => source as unknown as EventSource,
  });
  live.start();
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(<App queryClient={queryClient} live={live} router={router} />);
  return { source };
}

describe("app shell", () => {
  it("has the landmarks and every section in the navigation", () => {
    stubSettings(false);
    renderApp("/markets");
    expect(screen.getByRole("banner")).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Main navigation" });
    for (const label of ["Markets", "Spot", "Wallet", "Orders", "Alerts", "Strategies"]) {
      expect(within(nav).getByRole("link", { name: label })).toBeInTheDocument();
    }
    for (const label of ["Runs", "Compare", "Live", "Data", "Settings"]) {
      expect(within(nav).getByRole("link", { name: label })).toBeInTheDocument();
    }
    expect(within(nav).getByText("Futures", { exact: false })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
    expect(within(nav).getByText("Bots", { exact: false })).toHaveAttribute("aria-disabled", "true");
    expect(screen.getByRole("main")).toBeInTheDocument();
  });

  it("a deep link opens its page directly", () => {
    stubSettings(false);
    renderApp("/spot");
    expect(screen.getByRole("heading", { level: 1, name: "Spot" })).toBeInTheDocument();
  });

  it("the root goes to markets and unknown pages say so", () => {
    stubSettings(false);
    renderApp("/");
    expect(screen.getByRole("heading", { level: 1, name: "Markets" })).toBeInTheDocument();
  });

  it("an unknown address shows the not-found page", () => {
    stubSettings(false);
    renderApp("/nowhere");
    expect(screen.getByRole("heading", { level: 1, name: "Page not found" })).toBeInTheDocument();
  });

  it("without the cookie the admin is off and admin controls are disabled", async () => {
    stubSettings(false);
    renderApp("/settings");
    expect(await screen.findByText("Not admin")).toBeInTheDocument();
    const action = await screen.findByRole("button", { name: "Change holdout" });
    expect(action).toBeDisabled();
    expect(action).toHaveAccessibleDescription("Open the startup link to use admin controls.");
  });

  it("with the cookie the admin controls are enabled", async () => {
    stubSettings(true);
    renderApp("/settings");
    expect(await screen.findByText("Admin")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Change holdout" })).toBeEnabled();
  });

  it("switching the theme changes the page and is saved", async () => {
    stubSettings(false);
    renderApp("/markets");
    await userEvent.click(screen.getByRole("button", { name: "Theme: Light" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(window.localStorage.getItem("pt.theme")).toBe("dark");
    expect(screen.getByRole("button", { name: "Theme: Dark" })).toBeInTheDocument();
  });

  it("switching the language changes the shell text and is saved", async () => {
    stubSettings(false);
    renderApp("/markets");
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Language" }), "es");
    expect(await screen.findByRole("navigation", { name: "Navegación principal" })).toBeVisible();
    expect(screen.getByRole("link", { name: "Mercados" })).toBeInTheDocument();
    expect(window.localStorage.getItem("pt.language")).toBe("es");
    expect(i18n.language).toBe("es");
  });

  it("an event from the stream shows in the top bar", async () => {
    stubSettings(false);
    const { source } = renderApp("/markets");
    act(() => {
      source.onopen?.();
      source.emit(
        "order_filled",
        JSON.stringify({
          id: 7,
          time: 1_700_000_000_000,
          kind: "order_filled",
          severity: "info",
          source: "paper",
          message: "BTCUSDT filled",
          data: {},
        }),
      );
    });
    expect(await screen.findByText(/Latest event: Order filled/)).toBeInTheDocument();
    expect(screen.getByText("Live feed on")).toBeInTheDocument();
  });
});
