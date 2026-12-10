import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

/* The trading pages against the real backend. The backend runs with PT_FAKE_MARKET=1, so prices
   come from the offline market (a slow wave around 60,000 BTC), not from the internet. */

const adminToken = (): string =>
  readFileSync(join(process.env.PT_E2E_DATA ?? "", "admin_token"), "utf8").trim();

async function lastPrice(request: APIRequestContext, symbol: string): Promise<number> {
  const body = await (await request.get(`/api/markets/${symbol}`)).json();
  return Number(body.last_price);
}

test.describe("markets", () => {
  test("search and quote filter narrow the table, a row opens Spot, favourites survive a reload", async ({
    page,
  }) => {
    await page.goto("/markets");
    const table = page.getByRole("table", { name: "Markets" });
    await expect(table.getByRole("button", { name: "BTCUSDT", exact: true })).toBeVisible();
    await page.getByRole("searchbox", { name: "Search" }).fill("eth");
    await expect(table.getByRole("button", { name: "ETHUSDT", exact: true })).toBeVisible();
    await expect(table.getByRole("button", { name: "BTCUSDT", exact: true })).toHaveCount(0);
    await page.getByRole("searchbox", { name: "Search" }).fill("");
    await page.getByRole("tab", { name: "BTC", exact: true }).click();
    await expect(table.getByRole("button", { name: "ETHBTC", exact: true })).toBeVisible();

    await page.getByRole("tab", { name: "USDT", exact: true }).click();
    await page.getByRole("button", { name: "Favourite BTCUSDT" }).click();
    await page.reload();
    await expect(page.getByRole("button", { name: "Favourite BTCUSDT" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    await table.getByRole("button", { name: "BTCUSDT", exact: true }).click();
    await expect(page).toHaveURL(/\/spot\/BTCUSDT$/);
  });
});

test.describe("spot", () => {
  test("the chart draws, the book shows 20 levels a side, and a book click fills the price", async ({
    page,
  }) => {
    await page.goto("/spot/BTCUSDT");
    await expect(page.locator(".chart canvas").first()).toBeVisible();
    await expect(page.getByRole("link", { name: /TradingView/i })).toBeVisible();
    await expect(page.getByRole("list", { name: "Asks" }).getByRole("button")).toHaveCount(20);
    await expect(page.getByRole("list", { name: "Bids" }).getByRole("button")).toHaveCount(20);

    const bid = page.getByRole("list", { name: "Bids" }).getByRole("button").first();
    const price = ((await bid.locator("span").first().textContent()) ?? "").replace(/,/g, "");
    await bid.click();
    const form = page.getByRole("form", { name: /Buy Limit order/ });
    await expect(form.getByLabel(/^Price/)).toHaveValue(price);
  });

  test("a resting limit order is listed and can be canceled", async ({ page, request }) => {
    await page.goto("/spot/BTCUSDT");
    const form = page.getByRole("form", { name: /Buy Limit order/ });
    await form.getByLabel(/^Price/).fill("1000");
    await form.getByLabel(/^Quantity/).fill("0.01");
    await page.getByRole("button", { name: "Buy BTC" }).click();

    const open = page.getByRole("table", { name: "Open orders" });
    await expect(open.getByRole("row").nth(1)).toBeVisible();
    await page.getByRole("button", { name: /^Cancel order/ }).first().click();
    await expect(open.getByText("Nothing to show.")).toBeVisible();
    await expect
      .poll(async () => {
        const left = await (await request.get("/api/orders?status=open&symbol=BTCUSDT")).json();
        return left.filter((o: { price: string }) => o.price === "1000").length;
      })
      .toBe(0);
  });

  test("a market buy fills, shows in trade history, and changes the wallet", async ({
    page,
    request,
  }) => {
    const before = await (await request.get("/api/wallet")).json();
    await page.goto("/spot/BTCUSDT");
    await page.getByRole("tab", { name: "Market", exact: true }).click();
    const form = page.getByRole("form", { name: /Buy Market order/ });
    await form.getByLabel(/^Amount/).fill("100");
    await page.getByRole("button", { name: "Buy BTC" }).click();

    await page.getByRole("tab", { name: "Trade history" }).click();
    await expect(page.getByRole("table", { name: "Trade history" }).getByRole("row").nth(1)).toBeVisible();
    const after = await (await request.get("/api/wallet")).json();
    const btc = (rows: { asset: string; free: string }[]) =>
      Number(rows.find((r) => r.asset === "BTC")?.free ?? "0");
    expect(btc(after)).toBeGreaterThan(btc(before));
  });
});

test("a live fill updates the open orders without a reload", async ({ page, request }) => {
  // A buy priced above the market crosses the book at once, so it fills without waiting.
  const price = await lastPrice(request, "BTCUSDT");
  const limit = (Math.ceil(price * 1.002 * 100) / 100).toFixed(2);
  await page.goto("/spot/BTCUSDT");
  const form = page.getByRole("form", { name: /Buy Limit order/ });
  await form.getByLabel(/^Price/).fill(limit);
  await form.getByLabel(/^Quantity/).fill("0.01");
  await page.getByRole("button", { name: "Buy BTC" }).click();

  await expect(page.getByRole("table", { name: "Open orders" }).getByText("Nothing to show.")).toBeVisible({
    timeout: 2_000,
  });
  await page.getByRole("tab", { name: "Trade history" }).click();
  await expect(page.getByRole("table", { name: "Trade history" }).getByRole("row").nth(1)).toBeVisible({
    timeout: 2_000,
  });
});

test("the wallet matches the API, and top-up is person-only", async ({ page, request }) => {
  await page.goto("/wallet");
  await expect(page.getByRole("button", { name: "Add funds" })).toBeDisabled();
  await expect(page.getByText("Open the startup link to use admin controls.").first()).toBeVisible();

  await expect(page.getByRole("heading", { name: "Live sub-wallets" })).toBeVisible();
  const api = await (await request.get("/api/wallet")).json();
  const usdt = api.find((r: { asset: string }) => r.asset === "USDT");
  const shown = new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 }).format(Number(usdt.free));
  await expect(page.getByRole("table", { name: "Balances" }).getByRole("row", { name: /^USDT/ }).first()).toContainText(
    shown,
  );

  await page.goto(`/?token=${adminToken()}`);
  await page.goto("/wallet");
  /* Wallet also has the spot <-> futures transfer form (F25), with its own Amount field. */
  await page.getByRole("region", { name: "Fund the spot wallet" }).getByRole("textbox", { name: "Amount" }).fill("100");
  await page.getByRole("button", { name: "Add funds" }).click();
  await expect
    .poll(async () => {
      const rows = await (await request.get("/api/wallet")).json();
      return rows.find((r: { asset: string }) => r.asset === "USDT").free;
    })
    .not.toBe(usdt.free);
});

test("the reset needs the word RESET", async ({ page }) => {
  await page.goto(`/?token=${adminToken()}`);
  await page.goto("/wallet");
  await page.getByRole("button", { name: "Reset wallet" }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByRole("button", { name: "Reset", exact: true })).toBeDisabled();
  await dialog.getByRole("textbox").fill("RESET");
  await expect(dialog.getByRole("button", { name: "Reset", exact: true })).toBeEnabled();
  await dialog.getByRole("button", { name: "Cancel" }).click();
});

test("alerts: a price alert is created, listed and deleted", async ({ page }) => {
  await page.goto("/alerts");
  const create = page.getByRole("region", { name: "New price alert" });
  await create.getByLabel("Price", { exact: true }).fill("100000");
  await create.getByRole("button", { name: "Add alert" }).click();
  const list = page.getByRole("table", { name: "Price alerts" });
  await expect(list.getByRole("row", { name: /BTCUSDT/ })).toBeVisible();
  await list.getByRole("button", { name: /^Delete alert/ }).first().click();
  await expect(list.getByRole("row", { name: /BTCUSDT/ })).toHaveCount(0);
});

test("settings: the language and the order confirmation survive a reload", async ({ page }) => {
  await page.goto("/settings");
  await page.getByRole("checkbox", { name: "Ask before placing an order" }).check();
  await page.getByRole("radio", { name: "Español" }).check();
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Ajustes" })).toBeVisible();
  await expect(page.getByRole("checkbox", { name: "Pedir confirmación antes de colocar una orden" })).toBeChecked();
  await page.getByRole("checkbox", { name: "Pedir confirmación antes de colocar una orden" }).uncheck();
  await page.getByRole("radio", { name: "English" }).check();
});

test("the Spot page passes axe in light and dark themes", async ({ page }) => {
  await page.goto("/spot/BTCUSDT");
  await expect(page.locator(".chart canvas").first()).toBeVisible();
  const light = await new AxeBuilder({ page }).analyze();
  expect(light.violations.map((v) => v.id), "light").toEqual([]);
  await page.getByRole("button", { name: /^Theme:/ }).click();
  const dark = await new AxeBuilder({ page }).analyze();
  expect(dark.violations.map((v) => v.id), "dark").toEqual([]);
});

test("a live run's sub-wallet shows on Wallet, and the total matches the API", async ({ page, request }) => {
  test.setTimeout(120_000);
  const auth = { authorization: `Bearer ${adminToken()}` };
  const guide = (await (await request.get("/api/guide")).json()) as { examples?: Record<string, string> };
  const code = Object.values(guide.examples ?? {})[0] ?? "";
  const started = await request.post("/api/live", {
    data: { symbol: "BTCUSDT", timeframe: "1m", quote: "100", code, seed: 0 },
    headers: auth,
  });
  expect(started.ok(), await started.text()).toBe(true);
  const run = (await started.json()) as { run_id: string };
  try {
    const subs = (await (await request.get("/api/wallet/sub-wallets")).json()) as {
      run_id: string;
      balances: { asset: string; free: string }[];
    }[];
    expect(subs.map((sub) => sub.run_id)).toContain(run.run_id);
    const total = (await (await request.get("/api/wallet/total")).json()) as { asset: string; free: string }[];

    await page.goto("/wallet");
    await expect(page.getByRole("heading", { name: "Live sub-wallets" })).toBeVisible();
    await expect(page.getByRole("table", { name: `Sub-wallet of run ${run.run_id}` })).toBeVisible();
    await expect(page.getByRole("link", { name: "Open live run" }).first()).toBeVisible();
    const body = await page.locator("main").innerText();
    const shown = (free: string) => new Intl.NumberFormat("en-US", { maximumFractionDigits: 8 }).format(Number(free));
    for (const row of total) {
      expect(body, `total ${row.asset}`).toContain(shown(row.free));
    }
  } finally {
    await request.post(`/api/live/${run.run_id}/stop`, { headers: auth });
  }
});

test("a filled order adds a chart marker, and a resting order a price line, within 2 s", async ({
  page,
  request,
}) => {
  await page.goto("/spot/BTCUSDT");
  const chart = page.locator(".chart");
  await expect(chart).toHaveAttribute("data-markers", /^\d+$/);
  await expect(chart).toHaveAttribute("data-price-lines", /^\d+$/);
  const lines = Number((await chart.getAttribute("data-price-lines")) ?? "0");
  const form = page.getByRole("form", { name: /Buy Limit order/ });
  await form.getByLabel(/^Price/).fill("1000");
  await form.getByLabel(/^Quantity/).fill("0.01");
  await page.getByRole("button", { name: "Buy BTC" }).click();
  await expect(chart).toHaveAttribute("data-price-lines", String(lines + 1), { timeout: 2_000 });
  await page.getByRole("button", { name: /^Cancel order/ }).first().click();

  const markers = Number((await chart.getAttribute("data-markers")) ?? "0");
  const price = await lastPrice(request, "BTCUSDT");
  const crossing = (Math.ceil(price * 1.002 * 100) / 100).toFixed(2);
  await form.getByLabel(/^Price/).fill(crossing);
  await form.getByLabel(/^Quantity/).fill("0.01");
  await page.getByRole("button", { name: "Buy BTC" }).click();
  await expect(chart).toHaveAttribute("data-markers", String(markers + 1), { timeout: 2_000 });
});
