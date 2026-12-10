/* F25 phase C tester: the Futures page against the real backend on the offline market. Serial
   steps share one account: fund the futures wallet, rest an order and see the mode refusal,
   refuse a crossing post-only order, hedge with a long and a short on BTC, an isolated ETH long,
   then compare every position row and the account with GET /api/positions and
   GET /api/futures/account; reduce-only capping; the leverage and margin refusals; funding; closes
   and mode changes when flat; the keyboard path; brackets for the admin and a non-admin; axe; and
   the Spanish walk. Expected numbers are worked out in comments. Each test gets a fresh browser
   context, so the admin cookie and the language are set again where a test needs them. */
import { readFileSync } from "node:fs";
import { join } from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

import en from "../src/i18n/en.json" with { type: "json" };
import es from "../src/i18n/es.json" with { type: "json" };

test.describe.configure({ mode: "serial" });

type ApiPosition = {
  symbol: string;
  side: "LONG" | "SHORT" | "BOTH";
  size: string;
  entry_price: string;
  mark_price: string;
  liquidation_price: string | null;
  margin: string;
  margin_ratio: string;
  leverage: number;
  unrealized_usdt: string;
};

type ApiLive = {
  leverage: number;
  margin_mode: "CROSS" | "ISOLATED";
  position_mode: "ONE_WAY" | "HEDGE";
  bracket_max_leverage: number;
};

const numberOf = (text: string): number => Number(text.replace(/,/g, "").replace("%", ""));
const adminToken = (): string =>
  readFileSync(join(process.env.PT_E2E_DATA ?? "", "admin_token"), "utf8").trim();

async function getJson<T>(request: APIRequestContext, path: string): Promise<T> {
  const response = await request.get(path);
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as T;
}

const apiPositions = (request: APIRequestContext) =>
  getJson<ApiPosition[]>(request, "/api/positions?market=futures");
const apiLive = (request: APIRequestContext, symbol: string) =>
  getJson<ApiLive>(request, `/api/futures/live/${symbol}`);
const apiAccount = (request: APIRequestContext) =>
  getJson<{
    wallet_balance: string;
    available: string;
    margin_used: string;
    unrealised_pnl: string;
    margin_ratio: string;
  }>(request, "/api/futures/account");
const apiOpenOrders = (request: APIRequestContext) =>
  getJson<Array<{ order_id: number }>>(request, "/api/orders?market=futures&status=open");

/* The best ask of the futures book: the stream fills it in after the page opens. */
async function bestAsk(request: APIRequestContext, symbol: string): Promise<number> {
  await expect
    .poll(async () => {
      const book = await getJson<{ asks: unknown[] }>(request, `/api/markets/${symbol}?market=futures`);
      return book.asks.length;
    })
    .toBeGreaterThan(0);
  const book = await getJson<{ asks: unknown[] }>(request, `/api/markets/${symbol}?market=futures`);
  const top = book.asks[0];
  return Array.isArray(top) ? Number(top[0]) : Number((top as { price: string }).price);
}

async function transferOnWallet(page: Page, amount: string): Promise<void> {
  await page.goto("/wallet");
  const form = page.getByRole("form", { name: "Transfer" });
  await form.getByLabel("Amount").fill(amount);
  await form.getByRole("button", { name: "Move from Spot to Futures" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Transfer done." })).toBeVisible();
}

async function openFutures(page: Page, symbol = "BTCUSDT"): Promise<void> {
  await page.goto(`/futures/${symbol}`);
  await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
  await expect(page.locator(".chart canvas").first()).toBeVisible();
}

/* The position rows as cell texts, one array per row. */
function positionRows(page: Page): Promise<string[][]> {
  return page
    .getByRole("table", { name: "Positions" })
    .locator("tbody tr")
    .evaluateAll((rows) => rows.map((row) => Array.from(row.querySelectorAll("td")).map((td) => td.textContent ?? "")));
}

/* The field's row of the account panel: its dt label and its dd value. */
function accountValue(page: Page, label: string) {
  return page.locator(".futures-account .summary > div", { has: page.locator("dt", { hasText: label }) }).locator("dd");
}

/* Keyboard only: Tab until the focused element matches (no script source is evaluated). */
type FocusMatch = { id?: string; role?: string; text?: string; label?: string };
async function tabTo(page: Page, match: FocusMatch, limit = 160): Promise<void> {
  for (let step = 0; step < limit; step += 1) {
    const reached = await page.evaluate((m: FocusMatch) => {
      const el = document.activeElement as HTMLElement | null;
      if (el === null) return false;
      if (m.id !== undefined && el.id !== m.id) return false;
      if (m.role !== undefined && el.getAttribute("role") !== m.role) return false;
      if (m.text !== undefined && el.textContent?.trim() !== m.text) return false;
      if (m.label !== undefined && el.getAttribute("aria-label") !== m.label) return false;
      return true;
    }, match);
    if (reached) {
      return;
    }
    await page.keyboard.press("Tab");
  }
  throw new Error(`Tab did not reach ${JSON.stringify(match)}`);
}

async function placeMarket(page: Page, symbol: string, side: "Buy" | "Sell", quantity: string, options: { positionSide?: "LONG" | "SHORT"; reduceOnly?: boolean } = {}) {
  await page.getByRole("tab", { name: "Market", exact: true }).click();
  await page.locator(`button.side.${side.toLowerCase()}`).click();
  if (options.positionSide !== undefined) {
    await page.getByLabel("Position side").selectOption(options.positionSide);
  }
  if (options.reduceOnly === true) {
    await page.getByRole("checkbox", { name: "Reduce-only" }).check();
  }
  await page.getByLabel(/^Quantity/).fill(quantity);
  await page.getByRole("button", { name: `${side} ${symbol.replace("USDT", "")}`, exact: true }).click();
}

test("the futures wallet is funded and BTC is set to 20x", async ({ page, request }) => {
  test.setTimeout(120_000);
  /* Hand: 2000 USDT moves from spot to futures; the leverage 20 is saved for BTCUSDT. */
  await transferOnWallet(page, "2000");
  await openFutures(page);
  await page.getByLabel(/^Leverage/).fill("20");
  await page.getByRole("button", { name: "Apply leverage" }).click();
  await expect(page.getByLabel(/^Leverage/)).toHaveValue("20");
  await expect.poll(async () => (await apiLive(request, "BTCUSDT")).leverage).toBe(20);
  const live = await apiLive(request, "BTCUSDT");
  await expect(page.getByText(`Maximum ${live.bracket_max_leverage}x at this position size.`)).toBeVisible();
});

test("a resting order refuses a position mode change until it is cancelled", async ({ page, request }) => {
  await openFutures(page);
  /* Hand: a buy of 0.01 BTC at 1000 is 10 USDT (above the 5 minimum) and far below the bid, so it
     rests and is an open order with no position. */
  await page.getByRole("tab", { name: "Limit", exact: true }).click();
  await page.getByLabel(/^Price/).fill("1000");
  await page.getByLabel(/^Quantity/).fill("0.01");
  await page.getByRole("button", { name: "Buy BTC", exact: true }).click();
  await expect.poll(async () => (await apiOpenOrders(request)).length).toBe(1);
  expect((await apiPositions(request)).length).toBe(0);

  await page.getByLabel("Position mode").selectOption("HEDGE");
  await expect(page.getByRole("alert").filter({ hasText: "Position mode cannot be changed if there exists open orders or positions." })).toBeVisible();
  await expect(page.getByLabel("Position mode")).toHaveValue("ONE_WAY");
  expect((await apiLive(request, "BTCUSDT")).position_mode).toBe("ONE_WAY");

  await page.getByRole("tab", { name: "Open orders" }).click();
  await page.getByRole("button", { name: /^Cancel order / }).click();
  await expect.poll(async () => (await apiOpenOrders(request)).length).toBe(0);
});

/* Product bug: every futures post-only order is refused with "LIMIT_MAKER does not take
   time_in_force". The backend's build_request gives LIMIT_MAKER the GTC time in force (LIMIT_MAKER
   is in its limit types) and the domain then refuses it. So a post-only order at a passive price
   is refused too, and the would-take refusal is never reached. */
test("a post-only buy above the best ask is refused at the price field", async ({ page, request }) => {
  await openFutures(page);
  const ask = await bestAsk(request, "BTCUSDT");
  /* Hand: the price is the best ask plus 1,000, so a buy at it would take the ask: refused with the
     would-take text. The margin is wide enough that the offline market, which drifts with time, does
     not move the ask above the price between the read and the order. The notional is that price
     times 0.001, above 5. */
  const price = String(Math.ceil(ask) + 1000);
  await page.getByRole("tab", { name: "Post only", exact: true }).click();
  await page.getByLabel(/^Price/).fill(price);
  await page.getByLabel(/^Quantity/).fill("0.001");
  await page.getByRole("button", { name: "Buy BTC", exact: true }).click();

  const alert = page.getByLabel(/^Price/).locator("xpath=ancestor::div[1]").getByRole("alert");
  await expect(alert).toContainText("A limit order would fill at once; choose a price away from the book.");
  await expect(alert).toContainText(`price ${price} crosses the best price`);
  await expect(page.getByLabel(/^Price/)).toHaveAttribute("aria-invalid", "true");
  expect((await apiOpenOrders(request)).length).toBe(0);
});

test("a post-only buy below the best bid rests as an open order", async ({ page, request }) => {
  await openFutures(page);
  /* Hand: a post-only buy of 0.01 at 1000 is 10 USDT (above the 5 minimum) and far below the bid,
     so it would rest as an open order. */
  await page.getByRole("tab", { name: "Post only", exact: true }).click();
  await page.getByLabel(/^Price/).fill("1000");
  await page.getByLabel(/^Quantity/).fill("0.01");
  await page.getByRole("button", { name: "Buy BTC", exact: true }).click();
  await expect.poll(async () => (await apiOpenOrders(request)).length).toBe(1);
  await page.getByRole("tab", { name: "Open orders" }).click();
  await page.getByRole("button", { name: /^Cancel order / }).click();
  await expect.poll(async () => (await apiOpenOrders(request)).length).toBe(0);
});

test("hedge mode holds a long and a short on BTC", async ({ page, request }) => {
  test.setTimeout(90_000);
  await openFutures(page);
  await page.getByLabel("Position mode").selectOption("HEDGE");
  await expect.poll(async () => (await apiLive(request, "BTCUSDT")).position_mode).toBe("HEDGE");

  /* Hand: a market buy of 0.01 at the ask opens the LONG leg (size +0.01); a market sell of 0.005
     on the SHORT leg opens size -0.005. */
  await placeMarket(page, "BTCUSDT", "Buy", "0.01", { positionSide: "LONG" });
  /* The form clears itself when the first order is accepted, so the second waits for it. */
  await expect.poll(async () => (await apiPositions(request)).map((p) => `${p.side}:${p.size}`)).toContain("LONG:0.01");
  await placeMarket(page, "BTCUSDT", "Sell", "0.005", { positionSide: "SHORT" });
  await expect.poll(async () => (await apiPositions(request)).map((p) => `${p.side}:${p.size}`).sort()).toEqual([
    "LONG:0.01",
    "SHORT:-0.005",
  ]);
  await expect
    .poll(async () => (await positionRows(page)).map((cells) => `${cells[0]} ${cells[1]} ${cells[2]}`).sort())
    .toEqual(["BTCUSDT Long 0.01", "BTCUSDT Short -0.005"]);
});

test("an isolated ETH long, and its margin mode cannot change to cross while it is open", async ({ page, request }) => {
  test.setTimeout(90_000);
  await openFutures(page, "ETHUSDT");
  await page.getByLabel("Margin mode").selectOption("ISOLATED");
  await expect.poll(async () => (await apiLive(request, "ETHUSDT")).margin_mode).toBe("ISOLATED");
  await page.getByLabel(/^Leverage/).fill("10");
  await page.getByRole("button", { name: "Apply leverage" }).click();
  await expect.poll(async () => (await apiLive(request, "ETHUSDT")).leverage).toBe(10);

  /* Hand: 0.1 ETH at the ask (about 3,000) is about 300 notional; at 10x its isolated margin is
     about 30. */
  await placeMarket(page, "ETHUSDT", "Buy", "0.1", { positionSide: "LONG" });
  await expect.poll(async () => (await apiPositions(request)).filter((p) => p.symbol === "ETHUSDT").length).toBe(1);

  await page.getByLabel("Margin mode").selectOption("CROSS");
  await expect(page.getByRole("alert").filter({ hasText: "Margin type cannot be changed if there exists open orders or positions." })).toBeVisible();
  await expect(page.getByLabel("Margin mode")).toHaveValue("ISOLATED");
  expect((await apiLive(request, "ETHUSDT")).margin_mode).toBe("ISOLATED");
});

test("every position row and the account equal the API, and axe finds nothing with positions open", async ({ page, request }) => {
  test.setTimeout(120_000);
  await openFutures(page);
  await expect.poll(async () => (await positionRows(page)).length).toBe(3);

  const dash = en.common.dash;
  /* The page refreshes every 2 seconds, so each poll reads the API again and compares. */
  const mismatches = async (): Promise<string[]> => {
    const api = await apiPositions(request);
    const rows = await positionRows(page);
    const problems: string[] = [];
    if (rows.length !== api.length) {
      problems.push(`rows ${rows.length} api ${api.length}`);
    }
    for (const p of api) {
      const label = p.side === "SHORT" ? "Short" : "Long";
      const row = rows.find((cells) => cells[0] === p.symbol && cells[1] === label);
      if (row === undefined) {
        problems.push(`no row ${p.symbol} ${label}`);
        continue;
      }
      const [, , size = "", entry = "", mark = "", liq = "", margin = "", ratio = "", pnl = ""] = row;
      if (Math.abs(numberOf(size) - Number(p.size)) > 1e-8) problems.push(`size ${p.symbol} ${size}`);
      if (Math.abs(numberOf(entry) - Number(p.entry_price)) > 1e-6) problems.push(`entry ${p.symbol} ${entry}`);
      if (Math.abs(numberOf(mark) - Number(p.mark_price)) > 1e-6) problems.push(`mark ${p.symbol} ${mark}`);
      if (p.liquidation_price === null) {
        if (liq !== dash) problems.push(`liq ${p.symbol} ${liq}`);
      } else if (Math.abs(numberOf(liq) - Number(p.liquidation_price)) > 1e-6) {
        problems.push(`liq ${p.symbol} ${liq}`);
      }
      if (Math.abs(numberOf(margin) - Number(p.margin)) > 1e-6) problems.push(`margin ${p.symbol} ${margin}`);
      if (Math.abs(numberOf(ratio) - Number(p.margin_ratio) * 100) > 0.005) problems.push(`ratio ${p.symbol} ${ratio}`);
      if (Math.abs(numberOf(pnl) - Number(p.unrealized_usdt)) > 1e-6) problems.push(`pnl ${p.symbol} ${pnl}`);
    }
    return problems;
  };
  await expect.poll(mismatches, { timeout: 15_000 }).toEqual([]);

  const api = await apiPositions(request);
  const long = api.find((p) => p.symbol === "BTCUSDT" && p.side === "LONG");
  const short = api.find((p) => p.symbol === "BTCUSDT" && p.side === "SHORT");
  const eth = api.find((p) => p.symbol === "ETHUSDT");
  expect(long?.size).toBe("0.01");
  expect(short?.size).toBe("-0.005");
  expect(eth?.size).toBe("0.1");
  /* Hand, for each leg: pnl = size x (mark - entry). A long below its entry loses; the short's
     size is negative, so it gains when the mark falls below its entry. */
  for (const p of [long, short, eth]) {
    if (p === undefined) throw new Error("a position is missing");
    expect(Number(p.unrealized_usdt)).toBeCloseTo(Number(p.size) * (Number(p.mark_price) - Number(p.entry_price)), 6);
  }
  /* Hand: a long's liquidation price is below its entry, a short's above it. */
  expect(Number(long?.liquidation_price)).toBeLessThan(Number(long?.entry_price));
  expect(Number(short?.liquidation_price)).toBeGreaterThan(Number(short?.entry_price));
  /* Hand: the margin of a leg is its size times its entry over its leverage. BTC long: 0.01 x
     60,166.16 / 20 = 30.08308 (the value the page showed); ETH: 0.1 x entry / 10 = entry / 100. */
  for (const p of [long, short, eth]) {
    if (p === undefined) throw new Error("a position is missing");
    expect(Number(p.margin)).toBeCloseTo((Math.abs(Number(p.size)) * Number(p.entry_price)) / p.leverage, 4);
  }

  /* The account: the page's numbers are the API's, and the unrealised P&L is the sum of the legs. */
  const accountMismatches = async (): Promise<string[]> => {
    const account = await apiAccount(request);
    const shown = async (label: string) => numberOf((await accountValue(page, label).textContent()) ?? "");
    const problems: string[] = [];
    if (Math.abs((await shown("Wallet balance")) - Number(account.wallet_balance)) > 1e-8) problems.push("wallet");
    if (Math.abs((await shown("Available")) - Number(account.available)) > 1e-8) problems.push("available");
    if (Math.abs((await shown("Margin used")) - Number(account.margin_used)) > 1e-6) problems.push("margin used");
    if (Math.abs((await shown("Unrealized P&L")) - Number(account.unrealised_pnl)) > 1e-6) problems.push("pnl");
    if (Math.abs((await shown("Margin ratio")) - Number(account.margin_ratio) * 100) > 0.005) problems.push("ratio");
    return problems;
  };
  await expect.poll(accountMismatches, { timeout: 15_000 }).toEqual([]);
  /* Hand: the account's unrealised P&L is the sum of the legs' P&L, read in one instant. The mark
     moves each second, so the two reads are retried until they agree. */
  await expect
    .poll(async () => {
      const legs = await apiPositions(request);
      const account = await apiAccount(request);
      const summed = legs.reduce((sum, p) => sum + Number(p.unrealized_usdt), 0);
      return Math.abs(summed - Number(account.unrealised_pnl)) < 1e-6;
    }, { timeout: 15_000 })
    .toBe(true);

  for (const theme of ["light", "dark"]) {
    await page.evaluate((value) => localStorage.setItem("pt.theme", value), theme);
    await page.reload();
    await expect(page.getByRole("table", { name: "Positions" })).toBeVisible();
    const results = await new AxeBuilder({ page }).analyze();
    expect(results.violations, `${theme}: ${results.violations.map((v) => v.id).join(", ")}`).toEqual([]);
  }
});

/* Product bug: the order form's "Available" reads the futures wallet's free cash, which is 0 once
   the cash has moved into the futures account, while the account panel shows the account's
   available cash. */
test("the order form's Available equals the account panel's Available", async ({ page, request }) => {
  await openFutures(page);
  await expect.poll(async () => (await apiPositions(request)).length).toBeGreaterThan(0);
  const account = await apiAccount(request);
  const formAvailable = page.getByRole("form").filter({ hasText: "Available:" }).locator("p.hint");
  await expect(formAvailable).toContainText(`Available: ${Number(account.available).toLocaleString("en-US", { maximumFractionDigits: 8 })} USDT`);
});

test("a reduce-only order is capped at the position and never flips it, and with no position it is refused", async ({ page, request }) => {
  await openFutures(page);
  /* Hand: the BTC LONG is 0.01. A reduce-only sell of 0.05 on the LONG leg fills 0.01 (the cap),
     closes it, and leaves the SHORT at -0.005: no flip to a short of 0.04. */
  await placeMarket(page, "BTCUSDT", "Sell", "0.05", { positionSide: "LONG", reduceOnly: true });
  await expect.poll(async () => (await apiPositions(request)).map((p) => `${p.symbol}:${p.side}:${p.size}`).sort()).toEqual([
    "BTCUSDT:SHORT:-0.005",
    "ETHUSDT:LONG:0.1",
  ]);

  /* Hand: the LONG leg is gone, so a reduce-only buy on it is refused with no position to reduce. */
  await placeMarket(page, "BTCUSDT", "Buy", "0.01", { positionSide: "LONG", reduceOnly: true });
  await expect(page.getByRole("alert")).toContainText("There is no position to reduce.");
  await expect(page.getByLabel(/^Quantity/)).toHaveAttribute("aria-invalid", "false");
});

test("a leverage above the bracket's maximum is refused at the control and by the API", async ({ page, request }) => {
  await openFutures(page);
  const live = await apiLive(request, "BTCUSDT");
  /* Hand: the bracket allows bracket_max_leverage at this notional; one more is refused. */
  const over = String(live.bracket_max_leverage + 1);
  await page.getByLabel(/^Leverage/).fill(over);
  await expect(page.getByRole("alert")).toContainText(`Leverage must be from 1 to ${live.bracket_max_leverage}.`);
  await expect(page.getByRole("button", { name: "Apply leverage" })).toBeDisabled();

  const response = await request.put(`/api/futures/live/BTCUSDT`, { data: { leverage: Number(over) } });
  expect(response.ok()).toBe(false);
  expect(await response.text()).toContain("leverage_above_bracket");
  expect((await apiLive(request, "BTCUSDT")).leverage).toBe(20);
});

test("the funding tab lists what the API lists", async ({ page, request }) => {
  await openFutures(page);
  await page.getByRole("tab", { name: "Funding" }).click();
  /* The fake market scripts no funding charge, and this run does not control when a funding time
     (00:00, 08:00, 16:00 UTC) falls, so the API list may be empty. Both cases are checked. */
  const funding = await getJson<Array<{ amount: string; rate: string }>>(request, "/api/futures/funding?symbol=BTCUSDT");
  if (funding.length === 0) {
    await expect(page.getByText(en.futures.noFunding)).toBeVisible();
  } else {
    const rows = await page.getByRole("table", { name: "Funding" }).locator("tbody tr").evaluateAll((trs) =>
      trs.map((tr) => Array.from(tr.querySelectorAll("td")).map((td) => td.textContent ?? "")),
    );
    expect(rows.length).toBe(funding.length);
    funding.forEach((row, index) => {
      expect(numberOf(rows[index]?.[4] ?? "")).toBeCloseTo(Number(row.amount), 6);
    });
  }
});

test("closes from the table, then the margin and position modes change when flat", async ({ page, request }) => {
  test.setTimeout(120_000);
  await openFutures(page, "ETHUSDT");
  await page.getByRole("button", { name: "Close the ETHUSDT position" }).click();
  await expect.poll(async () => (await apiPositions(request)).filter((p) => p.symbol === "ETHUSDT").length).toBe(0);
  await page.getByLabel("Margin mode").selectOption("CROSS");
  await expect.poll(async () => (await apiLive(request, "ETHUSDT")).margin_mode).toBe("CROSS");
  await page.getByLabel("Margin mode").selectOption("ISOLATED");
  await expect.poll(async () => (await apiLive(request, "ETHUSDT")).margin_mode).toBe("ISOLATED");

  await openFutures(page);
  await page.getByRole("button", { name: "Close the BTCUSDT position" }).click();
  await expect.poll(async () => (await apiPositions(request)).length).toBe(0);
  await expect(page.getByRole("table", { name: "Positions" }).getByText("No open positions.")).toBeVisible();

  /* Hand: flat with no orders, the account's position mode goes back to one-way. */
  await page.getByLabel("Position mode").selectOption("ONE_WAY");
  await expect.poll(async () => (await apiLive(request, "BTCUSDT")).position_mode).toBe("ONE_WAY");
});

test("keyboard only: a market buy, its focus, and the close", async ({ page, request }) => {
  test.setTimeout(120_000);
  await openFutures(page);
  /* The order type tabs are one tab stop: Tab lands on the selected tab (Limit), then the arrow
     keys move along the list, as in any tablist. */
  await tabTo(page, { role: "tab", text: en.futures.kind.LIMIT });
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("ArrowRight");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("tab", { name: en.futures.kind.MARKET, exact: true })).toHaveAttribute("aria-selected", "true");
  await tabTo(page, { id: "futures-quantity" });
  expect(await page.evaluate(() => document.activeElement?.matches(":focus-visible") ?? false)).toBe(true);
  const outline = await page.evaluate(() => {
    const style = getComputedStyle(document.activeElement as Element);
    return style.outlineStyle !== "none" || style.boxShadow !== "none";
  });
  expect(outline).toBe(true);
  await page.keyboard.type("0.001");
  await tabTo(page, { text: "Buy BTC" });
  await page.keyboard.press("Enter");
  await expect.poll(async () => (await apiPositions(request)).filter((p) => p.symbol === "BTCUSDT").length).toBe(1);

  await tabTo(page, { label: "Close the BTCUSDT position" });
  await page.keyboard.press("Enter");
  await expect.poll(async () => (await apiPositions(request)).length).toBe(0);
});

test("a one-way short is labelled Short", async ({ page, request }) => {
  await openFutures(page);
  await placeMarket(page, "BTCUSDT", "Sell", "0.001");
  /* Hand: the size is negative (-0.001), so the side must read Short. The row is awaited by its
     side cell, since the table shows an empty row until the first poll brings the position. */
  await expect.poll(async () => (await positionRows(page))[0]?.[1] ?? "").toBe("Short");
  await page.getByRole("button", { name: "Close the BTCUSDT position" }).click();
  await expect.poll(async () => (await apiPositions(request)).length).toBe(0);
});

test("the brackets: an admin edit saves and reads back, a non-admin sees them read-only and is refused", async ({ page, browser, request }) => {
  test.setTimeout(120_000);
  /* Hand: tier 1 of BTCUSDT is changed from 125x to 100x and saved (tier 2 is 100x, so the rule
     "max leverage must not rise" still holds), read back, then put back. */
  await page.goto(`/?token=${adminToken()}`);
  await page.goto("/settings");
  const form = page.getByRole("form", { name: "Brackets of BTCUSDT" });
  const cell = form.getByRole("textbox", { name: "Tier 1, Max leverage" });
  const original = await cell.inputValue();
  await cell.fill("100");
  await form.getByRole("button", { name: "Save brackets" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Brackets saved." })).toBeVisible();
  const saved = await getJson<{ tiers: Array<{ max_leverage: number }>; approximate: boolean }>(request, "/api/futures/brackets/BTCUSDT");
  expect(saved.tiers[0]?.max_leverage).toBe(100);
  expect(saved.approximate).toBe(false);
  await cell.fill(original);
  await form.getByRole("button", { name: "Save brackets" }).click();
  await expect(page.getByRole("status").filter({ hasText: "Brackets saved." })).toBeVisible();
  const restored = await getJson<{ tiers: Array<{ max_leverage: number }> }>(request, "/api/futures/brackets/BTCUSDT");
  expect(restored.tiers[0]?.max_leverage).toBe(Number(original));

  const guest = await browser.newContext({ baseURL: test.info().project.use.baseURL });
  try {
    const guestPage = await guest.newPage();
    await guestPage.goto("/settings");
    const guestForm = guestPage.getByRole("form", { name: "Brackets of BTCUSDT" });
    await expect(guestForm.getByRole("textbox", { name: "Tier 1, Max leverage" })).toBeDisabled();
    await expect(guestForm.getByRole("button", { name: "Save brackets" })).toBeDisabled();
    const response = await request.put("/api/futures/brackets/BTCUSDT", {
      data: { tiers: [{ floor: "0", cap: null, max_leverage: 20, mmr: "0.004", cum: null }] },
    });
    expect([401, 403]).toContain(response.status());
    expect(await response.text()).toContain("admin_required");
  } finally {
    await guest.close();
  }
});

test("axe finds nothing on Settings with a brackets error shown, in both themes", async ({ page }) => {
  test.setTimeout(90_000);
  await page.goto(`/?token=${adminToken()}`);
  await page.goto("/settings");
  const form = page.getByRole("form", { name: "Brackets of BTCUSDT" });
  await form.getByRole("textbox", { name: "Tier 2, Maintenance margin rate" }).fill("abc");
  await form.getByRole("button", { name: "Save brackets" }).click();
  await expect(form.getByRole("row").nth(2).getByRole("alert")).toContainText("not valid");
  for (const theme of ["light", "dark"]) {
    await page.evaluate((value) => localStorage.setItem("pt.theme", value), theme);
    await page.reload();
    await expect(page.getByRole("form", { name: "Brackets of BTCUSDT" })).toBeVisible();
    const results = await new AxeBuilder({ page }).analyze();
    expect(results.violations, `${theme}: ${results.violations.map((v) => v.id).join(", ")}`).toEqual([]);
  }
});

test("the Spanish walk shows no English futures text and the Spanish refusal", async ({ page }) => {
  test.setTimeout(120_000);
  /* Every English value of the futures strings that differs from its Spanish one must be absent. */
  const englishValues = (): string[] => {
    const out: string[] = [];
    const walk = (node: unknown, spanish: unknown) => {
      if (typeof node === "string") {
        if (!node.includes("{{") && node !== spanish) out.push(node);
        return;
      }
      if (node !== null && typeof node === "object") {
        for (const [key, value] of Object.entries(node)) {
          walk(value, (spanish as Record<string, unknown> | undefined)?.[key]);
        }
      }
    };
    walk(en.futures, es.futures);
    return out;
  };

  await page.goto("/settings");
  await page.getByRole("radio", { name: "Español" }).check();
  await openFutures(page);
  for (const tabName of [es.futures.openOrders, es.futures.history, es.futures.funding, es.futures.transactions, es.futures.positions]) {
    await page.getByRole("tab", { name: tabName }).click();
  }
  const text = await page.evaluate(() => document.body.innerText);
  const leaked = englishValues().filter((value) => text.includes(value));
  expect(leaked).toEqual([]);

  /* Hand: a leverage of 999 is above 125, so the Spanish range text shows with the maximum 125. */
  await page.getByLabel(new RegExp(`^${es.futures.leverage}`)).fill("999");
  await expect(page.getByRole("alert")).toHaveText(String(es.futures.leverageRange).replace("{{max}}", "125"));
});

test("a Spanish backend error shows its Spanish hint, not the English one", async ({ page }) => {
  await page.goto("/settings");
  await page.getByRole("radio", { name: "Español" }).check();
  await openFutures(page);
  /* Hand: a reduce-only buy with no LONG position is refused with a hint in English. */
  await page.getByRole("tab", { name: es.futures.kind.MARKET, exact: true }).click();
  await page.getByLabel(new RegExp(`^${es.order.quantity}`)).fill("0.001");
  await page.getByRole("checkbox", { name: es.futures.reduceOnly }).check();
  await page.locator("button.side.buy").click();
  const submit = es.futures.submit.replace("{{side}}", es.side.BUY).replace("{{symbol}}", "BTC");
  await page.getByRole("button", { name: submit, exact: true }).click();
  const alert = page.getByRole("alert");
  await expect(alert).toContainText(es.errors.reduce_only_no_position);
  await expect(alert).toContainText(es.errorDetails.hint);
});
