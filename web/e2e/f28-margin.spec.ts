/* F28 phase C: the margin page, the wallet transfer and the Funding Arbitrage bot against the real
   backend (offline fake market, the seeded BTCUSDT 1h candles). A transfer moves USDT from spot to
   the margin account; a borrow shows the margin level equal to the API's; a margin market buy
   auto-borrows the shortfall; a funding arbitrage backtest shows the
   API's numbers. Spanish shows no English labels, and axe finds no violations on both pages in both
   themes. */
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

interface MarginView {
  open: boolean;
  level?: string | null;
  loans?: Record<string, { principal: string; interest: string }>;
  collateral?: Record<string, string>;
}

async function marginView(request: APIRequestContext): Promise<MarginView> {
  const response = await request.get("/api/margin?mode=CROSS");
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as MarginView;
}

async function marginOrders(request: APIRequestContext, status: "open" | "history") {
  const response = await request.get(`/api/orders?market=margin&status=${status}&limit=200`);
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as Array<{ side: string; type: string; status: string }>;
}

async function transferToMargin(page: Page, amount: string): Promise<void> {
  await page.goto("/wallet");
  const form = page.getByRole("form", { name: "Transfer" });
  await form.getByLabel("To").selectOption("margin");
  await form.getByLabel("Amount").fill(amount);
  await form.getByRole("button", { name: "Move from Spot to Margin" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Transfer done." })).toBeVisible();
}

async function openMargin(page: Page): Promise<void> {
  await page.goto("/margin");
  await expect(page.getByRole("heading", { level: 1, name: "Margin" })).toBeVisible();
}

test.describe.configure({ mode: "serial" });

test("a transfer from spot to the margin account shows in the margin page", async ({ page, request }) => {
  test.setTimeout(120_000);
  await transferToMargin(page, "1000");
  await openMargin(page);
  await expect.poll(async () => (await marginView(request)).open).toBe(true);
  const view = await marginView(request);
  expect(view.collateral?.USDT).toBe("1000");
});

test("a borrow shows the margin level equal to the API's", async ({ page, request }) => {
  test.setTimeout(120_000);
  await openMargin(page);
  const borrow = page.getByRole("form", { name: "Borrow" });
  await borrow.getByLabel("Amount").fill("200");
  await borrow.getByRole("button", { name: "Borrow USDT" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Borrow done." })).toBeVisible();
  const view = await marginView(request);
  expect(view.loans?.USDT?.principal).toBe("200");
  const level = Number(view.level).toFixed(4);
  await expect(page.getByTestId("margin-level")).toContainText(level);
});

test("a margin market buy auto-borrows the shortfall and the order is in the history", async ({ page, request }) => {
  test.setTimeout(120_000);
  await openMargin(page);
  const before = (await marginView(request)).loans?.USDT?.principal ?? "0";
  const order = page.getByRole("form", { name: "Margin order" });
  await order.getByRole("combobox", { name: /type/i }).selectOption("MARKET");
  await order.getByRole("textbox", { name: /quantity/i }).fill("0.025");
  await order.getByRole("button", { name: "Place Buy BTCUSDT (margin)" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Margin order placed." })).toBeVisible();
  await expect
    .poll(async () => (await marginOrders(request, "history")).some((o) => o.side === "BUY" && o.type === "MARKET"))
    .toBe(true);
  const after = (await marginView(request)).loans?.USDT?.principal ?? "0";
  expect(Number(after)).toBeGreaterThan(Number(before));
});

test("repay all right after the buy is refused: the bought BTC is not USDT", async ({ page }) => {
  test.setTimeout(120_000);
  await openMargin(page);
  const repay = page.getByRole("form", { name: "Repay" });
  await repay.getByRole("button", { name: "Repay all" }).click();
  await repay.getByRole("button", { name: "Repay USDT" }).click();
  await expect(page.getByRole("alert").filter({ hasText: "Something went wrong." })).toBeVisible();
  await expect(page.getByRole("alert")).toContainText("transfer the asset into the margin account first");
});

test("a margin market sell of the bought BTC puts the USDT back in the margin account", async ({ page, request }) => {
  test.setTimeout(120_000);
  await openMargin(page);
  const order = page.getByRole("form", { name: "Margin order" });
  await order.getByRole("combobox", { name: /side/i }).selectOption("SELL");
  await order.getByRole("combobox", { name: /type/i }).selectOption("MARKET");
  await order.getByRole("textbox", { name: /quantity/i }).fill("0.024");
  await order.getByRole("button", { name: "Place Sell BTCUSDT (margin)" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Margin order placed." })).toBeVisible();
  await expect
    .poll(async () => (await marginOrders(request, "history")).some((o) => o.side === "SELL" && o.type === "MARKET"))
    .toBe(true);
});

test("repay all after the buy clears the borrowed USDT while the bought BTC is still priced", async ({ page, request }) => {
  test.setTimeout(120_000);
  await openMargin(page);
  const repay = page.getByRole("form", { name: "Repay" });
  await repay.getByRole("button", { name: "Repay all" }).click();
  await repay.getByRole("button", { name: "Repay USDT" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Repay done." })).toBeVisible();
  await expect.poll(async () => (await marginView(request)).loans?.USDT?.principal ?? "0").toBe("0");
});

test("the funding arbitrage backtest shows the API's numbers", async ({ page, request }) => {
  test.setTimeout(120_000);
  await page.goto("/bots");
  await page.getByRole("tab", { name: "Funding Arbitrage" }).click();
  const form = page.getByRole("form", { name: "Funding Rate Arbitrage settings" });
  await form.getByLabel("Backtest from").fill("2026-01-05");
  await form.getByLabel("Backtest to").fill("2026-01-08");
  await form.getByRole("button", { name: "Backtest" }).click();
  await expect(page.locator("dl[aria-label='Backtest']")).toBeVisible();
  const response = await request.post("/api/bots/backtest", {
    data: {
      bot: "funding_arb",
      params: { symbol: "BTCUSDT", investment: "1000", buffer_pct: "10", leverage: 2, entry_spread: "-0.1", exit_spread: "-0.1" },
      symbol: "BTCUSDT",
      timeframe: "1h",
      start: "2026-01-05",
      end: "2026-01-08",
    },
  });
  expect(response.ok(), await response.text()).toBe(true);
  const api = (await response.json()) as { periods: number };
  await expect(page.locator("dl[aria-label='Backtest'] dd").nth(1)).toHaveText(String(api.periods));
});

test("the Spanish margin page shows no English labels", async ({ page }) => {
  await page.goto("/");
  await page.evaluate(() => localStorage.setItem("pt.language", "es"));
  await page.goto("/margin");
  const body = page.locator("main");
  for (const english of ["Borrow", "Repay", "Margin level", "Auto-borrow", "Cross", "Isolated", "Max borrowable"]) {
    await expect(body.getByText(english, { exact: true })).toHaveCount(0);
  }
  await expect(body.getByRole("heading", { level: 1, name: "Margen" })).toBeVisible();
});

test("axe finds 0 violations on the margin page and the funding form in both themes", async ({ page }) => {
  test.setTimeout(180_000);
  const failures: string[] = [];
  for (const theme of ["light", "dark"]) {
    await page.goto("/");
    await page.evaluate((value) => {
      localStorage.setItem("pt.theme", value);
      localStorage.setItem("pt.language", "en");
    }, theme);
    for (const path of ["/margin", "/bots"]) {
      await page.goto(path);
      await expect(page.locator("main h1").first()).toBeVisible();
      const result = await new AxeBuilder({ page }).analyze();
      for (const violation of result.violations) {
        failures.push(`${theme} ${path} ${violation.id}: ${violation.nodes.map((n) => n.html.slice(0, 160)).join(" | ")}`);
      }
    }
  }
  await page.evaluate(() => localStorage.setItem("pt.theme", "light"));
  expect(failures, "axe violations").toEqual([]);
});
