/* F21: the Bots page against the real backend (offline fake market, the host sandbox, the seeded
   BTCUSDT 1h candles). A grid is previewed, backtested and created; its numbers equal the API's;
   it is stopped. A rebalance session starts and shows up as a session. Axe finds no violations on
   the page in both themes, and the Spanish page shows no English labels. */
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

const numberOf = (text: string): number => Number(text.replace(/,/g, ""));

async function apiNumbers(request: APIRequestContext, runId: string): Promise<Record<string, unknown>> {
  const response = await request.get(`/api/bots/live/${encodeURIComponent(runId)}`);
  expect(response.ok(), await response.text()).toBe(true);
  return ((await response.json()) as { bot_numbers: Record<string, unknown> }).bot_numbers;
}

type RebalanceApi = {
  rebalances: number;
  hold_value: string | null;
  pnl_vs_hold: string | null;
  targets: Record<string, string>;
  current: Record<string, string> | null;
};

async function rebalanceApi(request: APIRequestContext, sessionId: string): Promise<RebalanceApi> {
  const response = await request.get(`/api/bots/live/${encodeURIComponent(sessionId)}`);
  expect(response.ok(), await response.text()).toBe(true);
  return ((await response.json()) as { bot_numbers: RebalanceApi }).bot_numbers;
}

async function openBots(page: Page): Promise<void> {
  await page.goto("/bots");
  await expect(page.getByRole("heading", { level: 1, name: "Bots" })).toBeVisible();
}

function idFromHref(href: string | null): string {
  return decodeURIComponent((href ?? "").split("/").pop() ?? "");
}

test("a grid is previewed, backtested, created, shows its numbers and is stopped", async ({ page, request }) => {
  test.setTimeout(180_000);
  await openBots(page);

  await page.getByRole("button", { name: "Preview" }).click();
  const levels = page.getByRole("table", { name: "Grid levels" });
  await expect(levels).toBeVisible();
  await expect(levels.getByRole("row")).toHaveCount(12);
  // Ten grids give eleven levels, drawn as horizontal lines on the candle chart.
  await expect(page.locator(".chart[data-price-levels='11']")).toBeVisible();

  await page.getByRole("button", { name: "Backtest" }).click();
  const backtest = page.getByRole("link", { name: "Open the saved run" });
  await expect(backtest).toBeVisible({ timeout: 90_000 });
  await expect(page.getByRole("heading", { name: "Backtest" })).toBeVisible();
  const runHref = await backtest.getAttribute("href");
  expect(runHref).toMatch(/^\/runs\//);
  await backtest.click();
  await expect(page).toHaveURL(/\/runs\/.+/);
  await page.goBack();
  await expect(page.getByRole("heading", { level: 1, name: "Bots" })).toBeVisible();

  // Going back reset the form, so the settings are previewed again before Create.
  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByRole("table", { name: "Grid levels" })).toBeVisible();
  await page.getByRole("button", { name: "Create" }).click();
  const opened = page.getByRole("link", { name: "Open the bot" });
  await expect(opened).toBeVisible({ timeout: 60_000 });
  const runId = idFromHref(await opened.getAttribute("href"));
  expect(runId).not.toBe("");

  const row = page.locator("tr", { hasText: runId });
  await expect(row).toBeVisible();
  await expect(row.locator("dd")).toHaveCount(6);
  await expect(row.getByRole("link", { name: "Spot Grid" })).toHaveAttribute("href", `/live/${encodeURIComponent(runId)}`);
  // Each number in the row equals the number the API gives for this run.
  const api = await apiNumbers(request, runId);
  await expect
    .poll(async () => numberOf((await row.locator("dd").nth(2).textContent()) ?? "NaN"))
    .toBeCloseTo(Number(api.total_pnl), 4);
  expect(numberOf((await row.locator("dd").nth(0).textContent()) ?? "NaN")).toBeCloseTo(Number(api.grid_profit), 4);
  expect(numberOf((await row.locator("dd").nth(5).textContent()) ?? "NaN")).toBe(api.matched_trades);

  await row.getByRole("button", { name: "Stop" }).click();
  await expect(row.getByText("Stopped", { exact: true })).toBeVisible({ timeout: 30_000 });
  const live = await request.get(`/api/live/${encodeURIComponent(runId)}`);
  expect(((await live.json()) as { status: string }).status).toBe("stopped");
});

test("a rebalance starts as an agent session and shows in the running list", async ({ page, request }) => {
  test.setTimeout(120_000);
  await openBots(page);
  await page.getByRole("tab", { name: "Rebalancing" }).click();

  await page.getByRole("button", { name: "Preview" }).click();
  await expect(page.getByRole("table", { name: "Planned orders" })).toBeVisible();

  await page.getByRole("button", { name: "Create" }).click();
  const opened = page.getByRole("link", { name: "Open the bot" });
  await expect(opened).toBeVisible({ timeout: 60_000 });
  const sessionId = idFromHref(await opened.getAttribute("href"));

  const session = await request.get(`/api/agents/${encodeURIComponent(sessionId)}`);
  expect(((await session.json()) as { driver: string }).driver).toBe("bot.rebalance");

  const row = page.locator("tr", { hasText: sessionId });
  await expect(row.getByRole("link", { name: "Rebalancing" })).toHaveAttribute(
    "href",
    `/agents/${encodeURIComponent(sessionId)}`,
  );

  await page.goto("/agents");
  await expect(page.getByRole("link", { name: sessionId })).toBeVisible();

  await openBots(page);
  await page.getByRole("tab", { name: "Rebalancing" }).click();
  const again = page.locator("tr", { hasText: sessionId });

  // The fake market moves the prices, so the numbers are compared with one API reading: the page
  // is given that reading, and each rebalance number in the row must equal it.
  const api = await rebalanceApi(request, sessionId);
  expect(api.current).not.toBeNull();
  const route = `**/api/bots/live/${encodeURIComponent(sessionId)}`;
  await page.route(route, (pinned) =>
    pinned.fulfill({ json: { run_id: sessionId, bot: "rebalance", bot_numbers: api } }),
  );
  await page.reload();
  await page.getByRole("tab", { name: "Rebalancing" }).click();
  const pinnedRow = page.locator("tr", { hasText: sessionId });
  const cell = (label: string) => pinnedRow.locator("dl > div").filter({ hasText: label }).locator("dd");
  await expect.poll(async () => numberOf((await cell("Rebalances").textContent()) ?? "NaN")).toBe(api.rebalances);
  expect(numberOf((await cell("Buy and hold value").textContent()) ?? "NaN")).toBeCloseTo(Number(api.hold_value), 2);
  expect(numberOf((await cell("P&L vs buy and hold").textContent()) ?? "NaN")).toBeCloseTo(Number(api.pnl_vs_hold), 2);
  for (const coin of Object.keys(api.targets)) {
    const shown = /now ([\d.,]+)%/.exec((await cell(coin).textContent()) ?? "")?.[1] ?? "NaN";
    expect(Math.abs(numberOf(shown) - Number(api.current?.[coin]))).toBeLessThan(0.06);
    expect(await cell(coin).textContent()).toContain(`target ${api.targets[coin]}%`);
  }
  await page.unroute(route);

  await again.getByRole("button", { name: "Stop" }).click();
  await expect(again.getByText("Stopped", { exact: true })).toBeVisible({ timeout: 30_000 });
});

test("axe finds 0 violations on the Bots page in both themes", async ({ page }) => {
  test.setTimeout(120_000);
  const failures: string[] = [];
  for (const theme of ["light", "dark"]) {
    await page.goto("/");
    await page.evaluate((value) => localStorage.setItem("pt.theme", value), theme);
    await openBots(page);
    await page.getByRole("button", { name: "Preview" }).click();
    await expect(page.getByRole("table", { name: "Grid levels" })).toBeVisible();
    const result = await new AxeBuilder({ page }).analyze();
    for (const violation of result.violations) {
      failures.push(`${theme} ${violation.id}: ${violation.nodes.map((n) => n.html.slice(0, 160)).join(" | ")}`);
    }
  }
  expect(failures, "axe violations").toEqual([]);
  await page.evaluate(() => localStorage.setItem("pt.theme", "light"));
});

test("the Spanish Bots page shows no English labels", async ({ page }) => {
  await page.goto("/");
  await page.evaluate(() => localStorage.setItem("pt.language", "es"));
  await openBots(page);
  await expect(page.getByRole("button", { name: "Vista previa" })).toBeVisible();
  const body = page.locator("main");
  for (const english of ["Preview", "Create", "Investment", "Running bots", "Trigger price", "Stop"]) {
    await expect(body.getByText(english, { exact: true })).toHaveCount(0);
  }
  await expect(body.getByText("Bots en marcha")).toBeVisible();
});
