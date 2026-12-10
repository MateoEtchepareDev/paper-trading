/* F25 phase C: the Futures page against the real backend (offline fake market). The wallet moves
   funds from spot to futures and back; a leveraged position opens from the form and its row equals
   the API; the liquidation and mark lines show on the chart; a margin mode change with an open
   position shows Binance's refusal; the position closes; a bracket edit shows one field error and
   then saves; axe finds no violations on the page in both themes. */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const numberOf = (text: string): number => Number(text.replace(/,/g, ""));

const adminToken = (): string =>
  readFileSync(join(process.env.PT_E2E_DATA ?? "", "admin_token"), "utf8").trim();

async function futuresPosition(request: APIRequestContext, symbol: string) {
  const response = await request.get(`/api/positions?market=futures&symbol=${symbol}`);
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as Array<Record<string, string | number | null>>;
}

/* The futures cash that can move back to spot: the wallet plus the manual account's free cash
   (a manual order moves the wallet's cash into the account), as GET /api/futures/account sums it. */
async function futuresFree(request: APIRequestContext): Promise<string> {
  const response = await request.get("/api/futures/account");
  expect(response.ok(), await response.text()).toBe(true);
  return ((await response.json()) as { available: string }).available;
}

async function openFutures(page: Page, symbol = "BTCUSDT"): Promise<void> {
  await page.goto(`/futures/${symbol}`);
  await expect(page.getByRole("heading", { level: 1, name: "Futures" })).toBeVisible();
  await expect(page.locator(".chart canvas").first()).toBeVisible();
}

async function transferOnWallet(page: Page, amount: string, from: "spot" | "futures"): Promise<void> {
  await page.goto("/wallet");
  const form = page.getByRole("form", { name: "Transfer" });
  if (from === "futures") {
    await form.getByLabel("From").selectOption("futures");
  }
  await form.getByLabel("Amount").fill(amount);
  const to = from === "spot" ? "Futures" : "Spot";
  await form.getByRole("button", { name: `Move from ${from === "spot" ? "Spot" : "Futures"} to ${to}` }).click();
  await expect(page.getByRole("status").filter({ hasText: "Transfer done." })).toBeVisible();
}

test.describe.configure({ mode: "serial" });

test("a leveraged position opens from the form, matches the API and draws its liquidation and mark lines", async ({
  page,
  request,
}) => {
  test.setTimeout(120_000);
  await transferOnWallet(page, "2000", "spot");

  await openFutures(page);
  await page.getByLabel(/^Leverage/).fill("20");
  await page.getByRole("button", { name: "Apply leverage" }).click();
  await expect(page.getByLabel(/^Leverage/)).toHaveValue("20");

  /* A market order fills against the live book, which the stream fills in after the page opens. */
  await expect
    .poll(async () => {
      const book = (await (await request.get("/api/markets/BTCUSDT?market=futures")).json()) as { asks: unknown[] };
      return book.asks.length;
    })
    .toBeGreaterThan(0);
  await page.getByRole("tab", { name: "Market", exact: true }).click();
  await page.getByRole("button", { name: "Buy", exact: true }).first().click();
  await page.getByLabel(/^Quantity/).fill("0.01");
  const table = page.getByRole("table", { name: "Positions" });
  const row = table.getByRole("row", { name: /BTCUSDT/ });
  await page.getByRole("button", { name: "Buy BTC" }).click();
  await expect(row).toBeVisible({ timeout: 15_000 });

  const [api] = (await futuresPosition(request, "BTCUSDT")) as Array<{
    size: string;
    entry_price: string;
    liquidation_price: string | null;
  }>;
  expect(api).toBeDefined();
  const cells = row.getByRole("cell");
  expect(numberOf((await cells.nth(2).textContent()) ?? "")).toBeCloseTo(Number(api?.size), 8);
  expect(numberOf((await cells.nth(3).textContent()) ?? "")).toBeCloseTo(Number(api?.entry_price), 2);
  expect(numberOf((await cells.nth(5).textContent()) ?? "")).toBeCloseTo(Number(api?.liquidation_price), 2);

  /* The liquidation line and the mark line are both on the chart. */
  const chart = page.locator(".chart");
  await expect
    .poll(async () => Number(await chart.getAttribute("data-price-levels")))
    .toBeGreaterThanOrEqual(2);
});

test("a margin mode change with an open position shows Binance's refusal", async ({ page, request }) => {
  await openFutures(page);
  expect((await futuresPosition(request, "BTCUSDT")).length).toBeGreaterThan(0);
  const margin = page.getByLabel("Margin mode");
  const before = await margin.inputValue();
  await margin.selectOption(before === "CROSS" ? "ISOLATED" : "CROSS");
  await expect(page.getByRole("alert").filter({ hasText: "Margin type cannot be changed" })).toBeVisible();
  await expect(margin).toHaveValue(before);
});

test("the position closes from the table and the funds move back to spot", async ({ page, request }) => {
  await openFutures(page);
  const table = page.getByRole("table", { name: "Positions" });
  await page.getByRole("button", { name: "Close the BTCUSDT position" }).click();
  await expect.poll(async () => (await futuresPosition(request, "BTCUSDT")).length).toBe(0);
  await expect(table.getByRole("row", { name: /BTCUSDT/ })).toHaveCount(0);

  const free = await futuresFree(request);
  await transferOnWallet(page, free, "futures");
  await expect.poll(() => futuresFree(request)).toBe("0");
});

test("a bracket edit shows the refused field on its row, then saves", async ({ page }) => {
  test.setTimeout(90_000);
  /* The startup link sets the admin cookie; the brackets are the person's to change. */
  await page.goto(`/?token=${adminToken()}`);
  await page.goto("/settings");
  const form = page.getByRole("form", { name: "Brackets of BTCUSDT" });
  await expect(page.getByText("Approximate", { exact: true }).first()).toBeVisible();

  const cell = form.getByRole("textbox", { name: "Tier 2, Maintenance margin rate" });
  const original = await cell.inputValue();
  await cell.fill("abc");
  await form.getByRole("button", { name: "Save brackets" }).click();
  await expect(form.getByRole("row").nth(2).getByRole("alert")).toContainText("not valid");
  await expect(cell).toHaveAttribute("aria-invalid", "true");

  await cell.fill(original);
  await form.getByRole("button", { name: "Save brackets" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Brackets saved." })).toBeVisible();
  await expect(form.getByRole("row").nth(2).getByRole("alert")).toHaveCount(0);
});

test("axe finds 0 violations on the Futures page in both themes", async ({ page }) => {
  for (const theme of ["light", "dark"]) {
    await page.goto("/futures/BTCUSDT");
    await page.evaluate((value) => localStorage.setItem("pt.theme", value), theme);
    await page.reload();
    await expect(page.getByRole("heading", { level: 1, name: "Futures" })).toBeVisible();
    const results = await new AxeBuilder({ page }).analyze();
    expect(results.violations, `${theme}: ${results.violations.map((v) => v.id).join(", ")}`).toEqual([]);
  }
});
