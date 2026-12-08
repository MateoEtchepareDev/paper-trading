import type { ReactElement } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import "../src/i18n";
import { i18n } from "../src/i18n";
import { BotForm } from "../src/components/bots/BotForm";
import { BotsPage } from "../src/pages/BotsPage";

/* F21 tester (web): the Bots page in Spanish has no English words on any tab, and each backend
   field error lands on the input it names. The chart is replaced by a stub: its drawing is not
   under test. */
vi.mock("../src/components/CandleChart", () => ({
  CandleChart: () => <div data-testid="chart" />,
}));

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function wrap(node: ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{node}</MemoryRouter>
    </QueryClientProvider>,
  );
}

/* English that a Spanish screen must not show. Whole words, so Binance's Spanish "stop-loss" and
   the brand "DCA" are not flagged. */
const ENGLISH: RegExp[] = [
  /\bPreview\b/,
  /\bCreate\b/,
  /\bStart\b/,
  /\bInvestment\b/,
  /\bTrigger\b/,
  /\bThreshold\b/,
  /\bInterval\b/,
  /\bTrailing\b/,
  /\bCooldown\b/,
  /\bRemove\b/,
  /\bAllocation\b/,
  /\bTake profit\b/i,
  /\bStop loss\b/i,
  /\bLower price\b/,
  /\bUpper price\b/,
  /\bNumber of grids\b/,
  /\bBase order\b/,
  /\bDCA order\b/,
  /\bTimeframe\b/,
  /\ballocations\b/,
  /\bmust be\b/,
  /\bis not\b/,
  /\bis below\b/,
  /\bis above\b/,
  /\bswap the two\b/,
  /\btry again\b/,
];

/* The English found, with the text around it, so a failure names the label. */
function englishIn(text: string): string[] {
  const found: string[] = [];
  for (const pattern of ENGLISH) {
    const match = pattern.exec(text);
    if (match) {
      const at = match.index;
      found.push(text.slice(Math.max(0, at - 30), at + match[0].length + 30));
    }
  }
  return found;
}

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => json([])),
  );
});

afterEach(async () => {
  vi.unstubAllGlobals();
  await i18n.changeLanguage("en");
});

describe("Spanish Bots page", () => {
  async function englishOnTab(kind: "grid" | "dca" | "rebalance"): Promise<string[]> {
    await i18n.changeLanguage("es");
    const { container, unmount } = wrap(<BotsPage />);
    fireEvent.click(screen.getByRole("tab", { name: i18n.t(`bots.kind.${kind}`) }));
    const visible = container.textContent ?? "";
    const attributes = Array.from(container.querySelectorAll("[aria-label],[placeholder],[title]"))
      .map((el) => `${el.getAttribute("aria-label") ?? ""} ${el.getAttribute("placeholder") ?? ""}`)
      .join(" | ");
    const found = englishIn(`${visible} | ${attributes}`);
    unmount();
    return found;
  }

  it("shows no English words on the grid tab, its labels and the running bots", async () => {
    expect(await englishOnTab("grid")).toEqual([]);
  });

  // Known product bug (F21 i18n): the Spanish DCA labels, help text and option keep the English
  // terms "Take profit", "Stop loss" and "Trailing" (es.json bots.*). The spec says no English in
  // Spanish. This test fails once they are translated: then remove the `.fails`.
  it("shows no English words on the DCA tab", async () => {
    expect(await englishOnTab("dca")).toEqual([]);
  });

  // Same known bug on the rebalance tab ("Take profit (%)", "Stop loss (%)" in es.json).
  it("shows no English words on the rebalance tab", async () => {
    expect(await englishOnTab("rebalance")).toEqual([]);
  });

  it("shows the rebalance coins error in Spanish, on the coins group", async () => {
    await i18n.changeLanguage("es");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json(
          {
            error: {
              code: "bot_params",
              message: "1 setting(s) of the rebalance bot need changes",
              hint: "set the allocations to 100",
              details: {
                coins: "allocations sum to 99, not 100. set the allocations to 100",
                location: "coins",
              },
            },
          },
          400,
        ),
      ),
    );
    wrap(<BotForm kind="rebalance" />);

    fireEvent.click(screen.getByRole("button", { name: "Vista previa" }));

    await waitFor(() => expect(document.getElementById("coins-error")).not.toBeNull());
    const message = document.getElementById("coins-error")?.textContent ?? "";
    expect(message).toContain("99");
    expect(englishIn(message)).toEqual([]);
  });

  // Known product bug: ErrorNotice shows the backend's hint as it is (English) in every language.
  it("shows a general backend error in Spanish, without the backend's English hint", async () => {
    // An error that names no field goes to the notice, and the notice shows the hint.
    await i18n.changeLanguage("es");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json(
          {
            error: {
              code: "bot_params",
              message: "1 setting(s) of the grid bot need changes",
              hint: "try again when the feed is back",
              details: {},
            },
          },
          400,
        ),
      ),
    );
    wrap(<BotForm kind="grid" />);

    fireEvent.click(screen.getByRole("button", { name: "Vista previa" }));

    const notice = await screen.findByRole("alert");
    expect(englishIn(notice.textContent ?? "")).toEqual([]);
  });
});

describe("field errors land on the input they name", () => {
  it("puts a DCA price deviation of 15.1 on the price deviation input only", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json(
          {
            error: {
              code: "bot_params",
              message: "1 setting(s) of the dca bot need changes",
              hint: "between 0.1 and 15",
              details: {
                price_deviation: "15.1 is above 15. the fall from the last buy: 0.1 to 15",
                location: "price_deviation",
              },
            },
          },
          400,
        ),
      ),
    );
    wrap(<BotForm kind="dca" />);

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));

    const input = await screen.findByLabelText("Price deviation (%)");
    await waitFor(() => expect(input).toHaveAttribute("aria-invalid", "true"));
    expect(screen.getByLabelText("Base order (quote)")).not.toHaveAttribute("aria-invalid");
    expect(screen.getByLabelText("DCA order (quote)")).not.toHaveAttribute("aria-invalid");
  });

  it("puts a rebalance threshold of 3 on the threshold input", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        json(
          {
            error: {
              code: "bot_params",
              message: "1 setting(s) of the rebalance bot need changes",
              hint: "one of 0.5, 1, 2, 5, 10, 20, 30, 50",
              details: {
                threshold: "'3' is not one of 0.5, 1, 2, 5, 10, 20, 30, 50. the drift",
                location: "threshold",
              },
            },
          },
          400,
        ),
      ),
    );
    wrap(<BotForm kind="rebalance" />);

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));

    const threshold = await screen.findByLabelText("Threshold (%)");
    await waitFor(() => expect(threshold).toHaveAttribute("aria-invalid", "true"));
    expect(screen.getByLabelText("Investment (quote)")).not.toHaveAttribute("aria-invalid");
  });
});
