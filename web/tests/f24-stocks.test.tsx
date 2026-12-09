import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import i18n from "i18next";
import { afterEach, describe, expect, it, vi } from "vitest";

import "../src/i18n";
import { AssetClassBadge } from "../src/components/AssetClassBadge";
import { DataPage } from "../src/pages/DataPage";

afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage("en");
});

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

describe("F24 asset-class badge", () => {
  it("shows the asset class in English", async () => {
    await i18n.changeLanguage("en");
    render(<AssetClassBadge assetClass="etf" />);
    expect(screen.getByText("ETF")).toBeInTheDocument();
  });

  it("shows the asset class in Spanish, with no English words", async () => {
    await i18n.changeLanguage("es");
    const { unmount } = render(<AssetClassBadge assetClass="stock" />);
    expect(screen.getByText("Acción")).toBeInTheDocument();
    unmount();
    const spanish = ["crypto", "stock", "etf", "index"].map((c) => i18n.t(`assets.${c}`));
    expect(spanish.join(" ")).not.toMatch(/Stock|Crypto|Index/);
    expect(i18n.t("research.data.added", { symbol: "SPY", assetClass: "ETF" })).toBe(
      "SPY añadido como ETF.",
    );
  });

  it("renders nothing while the class is unknown", () => {
    const { container } = render(<AssetClassBadge assetClass={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });
});

describe("F24 Data page: add a Yahoo symbol", () => {
  it("posts the upper-cased ticker with its asset class and confirms it", async () => {
    await i18n.changeLanguage("en");
    const calls: Array<{ url: string; method: string; body: string | undefined }> = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        calls.push({ url, method: init?.method ?? "GET", body: init?.body as string | undefined });
        if (url.startsWith("/api/symbols") && init?.method === "POST") {
          return json({ symbol: "NVDA", venue: "yahoo", asset_class: "stock", status: "TRADING", base_asset: "NVDA", quote_asset: "USD", tick_size: "0.01", lot_step: "1", min_notional: "1" }, 201);
        }
        if (url.startsWith("/api/symbols")) {
          return json([{ symbol: "SPY", venue: "yahoo", asset_class: "etf", status: "TRADING", base_asset: "SPY", quote_asset: "USD", tick_size: "0.01", lot_step: "1", min_notional: "1" }]);
        }
        return json([]);
      }),
    );
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <DataPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    const form = screen.getByRole("form", { name: "Add a Yahoo symbol" });
    fireEvent.change(screen.getByLabelText("Yahoo ticker"), { target: { value: " nvda " } });
    fireEvent.click(screen.getByRole("button", { name: "Add symbol" }));

    await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("NVDA added as Stock."));
    const post = calls.find((call) => call.method === "POST");
    expect(post?.url).toBe("/api/symbols");
    expect(JSON.parse(post?.body ?? "{}")).toEqual({ symbol: "NVDA", asset_class: "stock" });
    expect(form).toBeInTheDocument();
  });
});

describe("F24 Data page: the list refreshes after a Yahoo download", () => {
  it("shows the new SPY dataset once the download finishes", async () => {
    await i18n.changeLanguage("en");
    let downloaded = false;
    const dataset = { exchange: "yahoo", symbol: "SPY", timeframe: "1d", start: 1, end: 2, candles: 5, gaps: 0 };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.startsWith("/api/data/download") && init?.method === "POST") {
          downloaded = true;
          return json({ symbol: "SPY", timeframe: "1d", start: 1, end: 2, downloaded: 5, already_stored: 0, gaps: [], warnings: [] });
        }
        if (url.startsWith("/api/data")) {
          return json(downloaded ? [dataset] : []);
        }
        return json([]);
      }),
    );
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <DataPage />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const form = screen.getByRole("form", { name: "Download candles" });
    fireEvent.change(within(form).getByLabelText("Start"), { target: { value: "2026-01-05" } });
    fireEvent.change(within(form).getByLabelText("End"), { target: { value: "2026-01-12" } });
    fireEvent.click(within(form).getByRole("button", { name: "Download" }));

    await waitFor(() => expect(screen.getByRole("row", { name: /SPY/ })).toBeInTheDocument());
  });
});
