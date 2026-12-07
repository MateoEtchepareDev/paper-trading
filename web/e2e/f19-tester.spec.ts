import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

/* F19 tester checks against the real backend (PT_FAKE_MARKET=1, started and stopped by
   playwright.config.ts). No source files are changed by these tests. */

const adminToken = (): string =>
  readFileSync(join(process.env.PT_E2E_DATA ?? "", "admin_token"), "utf8").trim();
const AUTH = () => ({ authorization: `Bearer ${adminToken()}` });

type Rules = {
  last_price: string;
  tick_size: string;
  step_size: string;
  min_qty: string;
  min_notional: string | null;
};

/* Canonical form of one amount: no grouping, no trailing zeros. Compared as strings, never floats. */
function canon(raw: string): string {
  const s = raw.replace(/[^\d.-]/g, "");
  const [whole = "0", fraction = ""] = s.split(".");
  let int = whole;
  let frac = fraction;
  frac = frac.replace(/0+$/, "");
  int = int.replace(/^(-?)0+(?=\d)/, "$1") || "0";
  return frac ? `${int}.${frac}` : int;
}

/* Every number on screen, canonicalised. */
function tokens(text: string): string[] {
  return (text.match(/-?\d[\d,]*(?:\.\d+)?/g) ?? []).map((t) => canon(t));
}

async function rules(request: APIRequestContext): Promise<Rules> {
  return (await request.get("/api/markets/BTCUSDT")).json();
}

/* Exact decimal helpers on integers scaled by 10^8 (no floats). */
const SCALE = 10n ** 8n;
function toScaled(s: string): bigint {
  const [i = "0", f = ""] = s.split(".");
  return BigInt(i) * SCALE + BigInt((f + "00000000").slice(0, 8));
}
function fromScaled(v: bigint): string {
  const neg = v < 0n;
  const a = neg ? -v : v;
  const i = a / SCALE;
  const f = (a % SCALE).toString().padStart(8, "0").replace(/0+$/, "");
  return `${neg ? "-" : ""}${i}${f ? `.${f}` : ""}`;
}
const ceilDiv = (a: bigint, b: bigint) => (a + b - 1n) / b;
const roundUp = (v: bigint, step: bigint) => ceilDiv(v, step) * step;

async function tableText(page: Page, name: string): Promise<string> {
  return (await page.getByRole("table", { name }).allInnerTexts()).join(" ");
}

/* The guide's first example strategy, for a live run. */
async function exampleCode(request: APIRequestContext): Promise<string> {
  const guide = (await (await request.get("/api/guide")).json()) as { examples?: Record<string, string> };
  return Object.values(guide.examples ?? {})[0] ?? "";
}

test.describe("F19 tester", () => {
  test.setTimeout(180_000);

  test("1 money: fills from the form show API decimal strings exactly", async ({ page, request }) => {
    await page.goto("/spot/BTCUSDT");

    // A limit buy far below the market rests (locks funds).
    const limitBuy = page.getByRole("form", { name: /Buy Limit order/ });
    await limitBuy.getByLabel(/^Price/).fill("1000");
    await limitBuy.getByLabel(/^Quantity/).fill("0.02");
    await page.getByRole("button", { name: "Buy BTC" }).click();

    // A market buy sized by the 25 % slider of the free USDT.
    await page.getByRole("tab", { name: "Market", exact: true }).click();
    await page.getByRole("form", { name: /Buy Market order/ }).locator('input[type="range"]').fill("25");
    await page.getByRole("button", { name: "Buy BTC" }).click();

    // A market sell sized by the 50 % slider of the free BTC.
    await page.locator(".side-switch").getByRole("button", { name: "Sell", exact: true }).click();
    await page.getByRole("form", { name: /Sell Market order/ }).locator('input[type="range"]').fill("50");
    await page.getByRole("button", { name: "Sell BTC" }).click();

    // A limit sell far above the market (rests).
    await page.getByRole("tab", { name: "Limit", exact: true }).click();
    const limitSell = page.getByRole("form", { name: /Sell Limit order/ });
    await limitSell.getByLabel(/^Price/).fill("200000");
    await limitSell.getByLabel(/^Quantity/).fill("0.02");
    await page.getByRole("button", { name: "Sell BTC" }).click();

    await page.goto("/wallet");
    await expect(page.getByRole("table", { name: "Balances" })).toContainText("USDT");
    const apiWallet = (await (await request.get("/api/wallet")).json()) as { asset: string; free: string; locked: string }[];
    const walletText = await tableText(page, "Balances");
    for (const row of apiWallet) {
      expect(tokens(walletText), `wallet ${row.asset} free`).toContain(canon(row.free));
      expect(tokens(walletText), `wallet ${row.asset} locked`).toContain(canon(row.locked));
    }
    const ledger = (await (await request.get("/api/wallet/ledger")).json()) as {
      free_delta: string;
      locked_delta: string;
      note: string | null;
    }[];
    const ledgerText = await page.locator("body").innerText();
    for (const row of ledger.slice(0, 20)) {
      expect(tokens(ledgerText), `ledger free ${row.free_delta}`).toContain(canon(row.free_delta));
      expect(tokens(ledgerText), `ledger locked ${row.locked_delta}`).toContain(canon(row.locked_delta));
      if (row.note !== null) {
        expect.soft(row.note, `ledger note ${row.note}`).not.toMatch(/\d\.\d{9,}/);
      }
    }
    expect.soft(walletText, "float artefact on Wallet").not.toMatch(/\d\.\d{9,}/);

    await page.goto("/orders");
    const apiFills = (await (await request.get("/api/fills")).json()) as { price: string; qty: string }[];
    expect(apiFills.length).toBeGreaterThan(0);
    await page.getByRole("tab", { name: "Trade history" }).click();
    const trades = tokens(await tableText(page, "Trade history"));
    for (const f of apiFills) {
      expect(trades, `fill price ${f.price}`).toContain(canon(f.price));
      expect(trades, `fill qty ${f.qty}`).toContain(canon(f.qty));
    }
  });

  test("1b money: 100 % stays within free, and one step above is refused", async ({ page, request }) => {
    const r = await rules(request);
    await page.goto("/spot/BTCUSDT");
    const price = String(Math.floor(Number(r.last_price)) + 1);
    const form = page.getByRole("form", { name: /Buy Limit order/ });
    await form.getByLabel(/^Price/).fill(price);
    await form.locator('input[type="range"]').fill("100");
    const quantity = await form.getByLabel(/^Quantity/).inputValue();
    expect(quantity).not.toBe("");
    const wallet = (await (await request.get("/api/wallet")).json()) as { asset: string; free: string }[];
    const free = wallet.find((w) => w.asset === "USDT")?.free ?? "0";
    const cost = fromScaled((toScaled(price) * toScaled(quantity)) / SCALE);
    expect(toScaled(cost) <= toScaled(free), "100 % cost within free USDT").toBe(true);

    const stepped = fromScaled(toScaled(quantity) + toScaled(r.step_size));
    await form.getByLabel(/^Quantity/).fill(stepped);
    const refused = await request.post("/api/orders", {
      data: { symbol: "BTCUSDT", side: "BUY", type: "LIMIT", price, quantity: stepped, tif: "GTC" },
      headers: AUTH(),
    });
    expect(refused.ok(), "backend refuses one step above free").toBe(false);
    console.log(`backend refusal: ${refused.status()} ${(await refused.text()).slice(0, 200)}`);
    // Finding if this fails: the form has no balance check, so only the backend refuses.
    expect.soft(await form.getByRole("alert").count(), "form refuses one step above free locally").toBeGreaterThan(0);
  });

  test("2 local checks match the backend at tick, step, min qty and min notional", async ({ page, request }) => {
    const r = await rules(request);
    const S = toScaled(r.step_size);
    const T = toScaled(r.tick_size);
    const M = toScaled(r.min_qty);
    const N = toScaled(r.min_notional ?? "0");
    const P = toScaled("1000");
    /* A quantity that clears the notional at 1000, rounded up to the step. */
    const need = ceilDiv(N * SCALE, P);
    const qOk = roundUp(need > M ? need : M, S) + S;
    /* A price that clears the notional at the minimum quantity, rounded up to the tick. */
    const pBig = roundUp(ceilDiv(N * SCALE, M), T);
    const cases: { label: string; price: string; qty: string }[] = [
      { label: "tick: at", price: "1000", qty: fromScaled(qOk) },
      { label: "tick: half a tick off", price: fromScaled(P + (T > 1n ? T / 2n : 1n)), qty: fromScaled(qOk) },
      { label: "tick: one tick up", price: fromScaled(P + T), qty: fromScaled(qOk) },
      { label: "step: half a step off", price: "1000", qty: fromScaled(qOk + (S > 1n ? S / 2n : 1n)) },
      { label: "notional: one step below", price: "1000", qty: fromScaled(qOk - S) },
      { label: "min qty: one step below", price: fromScaled(pBig), qty: fromScaled(M - S) },
      { label: "min qty: at", price: fromScaled(pBig), qty: fromScaled(roundUp(M, S)) },
    ];

    const mismatches: string[] = [];
    const report: string[] = [];
    for (const c of cases) {
      await page.goto("/spot/BTCUSDT");
      const form = page.getByRole("form", { name: /Buy Limit order/ });
      await form.getByLabel(/^Price/).fill(c.price);
      await form.getByLabel(/^Quantity/).fill(c.qty);
      await page.waitForTimeout(50);
      const local = await form.locator("button.submit").isEnabled();
      const res = await request.post("/api/orders", {
        data: { symbol: "BTCUSDT", side: "BUY", type: "LIMIT", price: c.price, quantity: c.qty, tif: "GTC" },
        headers: AUTH(),
      });
      const backend = res.ok();
      report.push(`${c.label}: price=${c.price} qty=${c.qty} local=${local} backend=${backend}`);
      if (local !== backend) {
        mismatches.push(`${c.label} price=${c.price} qty=${c.qty} local=${local} backend=${backend}`);
      }
      if (backend) {
        const body = await res.json();
        const id = Array.isArray(body) ? body[0]?.order_id : body.order_id;
        if (id !== undefined) {
          await request.delete(`/api/orders/${id}`, { headers: AUTH() });
        }
      }
    }
    console.log(`rules ${JSON.stringify(r)}\n${report.join("\n")}`);
    expect(mismatches, "local verdict differs from backend").toEqual([]);
  });

  test("3 order types show their fields, and cancel all releases the lock", async ({ page, request }) => {
    await page.goto("/spot/BTCUSDT");
    // Some BTC to sell.
    await page.getByRole("tab", { name: "Market", exact: true }).click();
    await page.getByRole("form", { name: /Buy Market order/ }).getByLabel(/^Amount/).fill("5000");
    await page.getByRole("button", { name: "Buy BTC" }).click();

    await page.locator(".side-switch").getByRole("button", { name: "Sell", exact: true }).click();
    const alerts: string[] = [];

    await page.getByRole("tab", { name: "Stop-Limit", exact: true }).click();
    const sl = page.getByRole("form", { name: /Sell Stop-Limit order/ });
    await sl.getByLabel(/^Stop price/).fill("1000");
    await sl.getByLabel(/^Price/).fill("999");
    await sl.getByLabel(/^Quantity/).fill("0.01");
    await page.getByRole("button", { name: "Sell BTC" }).click();
    alerts.push(...(await sl.getByRole("alert").allInnerTexts()));

    await page.getByRole("tab", { name: "Trailing Stop", exact: true }).click();
    const ts = page.getByRole("form", { name: /Sell Trailing Stop order/ });
    await ts.getByLabel(/^Activation price/).fill("1000");
    await ts.getByLabel(/^Trailing/).fill("100");
    await ts.getByLabel(/^Quantity/).fill("0.01");
    console.log(`trailing submit enabled: ${await ts.locator("button.submit").isEnabled()}`);
    await page.getByRole("button", { name: "Sell BTC" }).click();
    await page.waitForTimeout(500);
    console.log(`trailing form text: ${(await ts.innerText()).split("\n").join(" | ")}`);
    alerts.push(...(await ts.getByRole("alert").allInnerTexts()));

    await page.getByRole("tab", { name: "OCO", exact: true }).click();
    const oco = page.getByRole("form", { name: /Sell OCO order/ });
    await oco.getByLabel(/^Limit price/).fill("200000");
    await oco.getByLabel(/^Stop price/).fill("1000");
    await oco.getByLabel(/^Take-profit price/).fill("210000");
    await oco.getByLabel(/^Quantity/).fill("0.01");
    console.log(`oco submit enabled: ${await oco.locator("button.submit").isEnabled()}`);
    await page.getByRole("button", { name: "Sell BTC" }).click();
    await page.waitForTimeout(500);
    console.log(`oco form text: ${(await oco.innerText()).split("\n").join(" | ")}`);
    alerts.push(...(await oco.getByRole("alert").allInnerTexts()));
    console.log(`form alerts: ${JSON.stringify(alerts)}`);

    const orders = (await (await request.get("/api/orders?status=open&symbol=BTCUSDT")).json()) as {
      type: string;
    }[];
    console.log(`open order types: ${orders.map((o) => o.type).join(", ")}`);
    expect.soft(orders.some((o) => /STOP/.test(o.type)), "a stop order is open").toBe(true);
    expect.soft(orders.some((o) => o.type === "LIMIT_MAKER") && orders.some((o) => o.type === "STOP_LOSS_LIMIT"), "both OCO legs are open").toBe(true);

    await page.goto("/spot/BTCUSDT");
    await page.getByRole("tab", { name: /Open orders/ }).click();
    const openText = await tableText(page, "Open orders");
    expect.soft(openText, "stop price shown in open orders").toContain("1,000");
    expect.soft(openText, "trailing or OCO shown in open orders").toMatch(/Trailing|OCO|Stop/i);

    await page.getByRole("button", { name: /Cancel all/ }).click();
    await expect(page.getByRole("table", { name: "Open orders" }).getByText("Nothing to show.")).toBeVisible();
    await page.goto("/wallet");
    await expect(page.getByRole("table", { name: "Balances" })).toContainText("USDT");
    const apiWallet = (await (await request.get("/api/wallet")).json()) as { asset: string; locked: string }[];
    for (const row of apiWallet) {
      expect(Number(row.locked), `locked ${row.asset}`).toBe(0);
    }
  });

  test("4 a limit crossed by the market fills live, and polling stops while hidden", async ({ page, request, context }) => {
    const r = await rules(request);
    await page.goto("/spot/BTCUSDT");
    await page.getByRole("tab", { name: "Trade history" }).click();
    const tradesTable = page.getByRole("table", { name: "Trade history" });
    const before = await tradesTable.getByRole("row").count();

    // A second tab on the Wallet page, to watch its balances without a reload.
    const wallet = await context.newPage();
    await wallet.goto("/wallet");
    const btcRow = () => wallet.getByRole("table", { name: "Balances" }).getByRole("row", { name: /^BTC/ });
    await expect(btcRow()).toBeVisible();
    const btcBefore = await btcRow().innerText();

    const price = Math.ceil(Number(r.last_price) * 1.002);
    const form = page.getByRole("form", { name: /Buy Limit order/ });
    await form.getByLabel(/^Price/).fill(String(price));
    await form.getByLabel(/^Quantity/).fill("0.001");
    const t0 = Date.now();
    await page.getByRole("button", { name: "Buy BTC" }).click();

    await expect.poll(async () => tradesTable.getByRole("row").count(), { timeout: 2_000 }).toBeGreaterThan(before);
    console.log(`trade row after ${Date.now() - t0} ms`);
    await expect.poll(async () => btcRow().innerText(), { timeout: 2_000 }).not.toBe(btcBefore);
    console.log(`wallet BTC row changed after ${Date.now() - t0} ms`);
    await wallet.close();

    // Count API requests over 5 s while visible, then while hidden.
    const window = async (): Promise<number> => {
      let n = 0;
      const onRequest = (req: { url(): string }) => {
        if (req.url().includes("/api/")) n += 1;
      };
      page.on("request", onRequest);
      await page.waitForTimeout(5_000);
      page.off("request", onRequest);
      return n;
    };
    const visible = await window();
    await page.evaluate(() => {
      Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "hidden" });
      Object.defineProperty(document, "hidden", { configurable: true, get: () => true });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    const hidden = await window();
    await page.evaluate(() => {
      Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
      Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
      document.dispatchEvent(new Event("visibilitychange"));
    });
    console.log(`api requests in 5 s: visible=${visible} hidden=${hidden}`);
    expect(hidden, "polling continues while hidden").toBeLessThan(Math.max(visible / 2, 3));
  });

  test("5 sub-wallets: Wallet's sub-wallet section and total equal /api/wallet/total", async ({ page, request }) => {
    const run = await request.post("/api/live", {
      data: { symbol: "BTCUSDT", timeframe: "1m", quote: "100", code: await exampleCode(request), seed: 0 },
      headers: AUTH(),
    });
    console.log(`POST /api/live ${run.status()} ${(await run.text()).slice(0, 300)}`);
    await page.goto("/wallet");
    await expect(page.getByRole("table", { name: "Balances" })).toContainText("USDT");
    const total = (await (await request.get("/api/wallet/total")).json()) as { asset: string; free: string; locked: string }[];
    const subs = (await (await request.get("/api/wallet/sub-wallets")).json()) as unknown[];
    console.log(`sub-wallets=${subs.length}`);
    await expect(page.getByRole("heading", { name: "Live sub-wallets" })).toBeVisible();
    const body = await page.locator("main").innerText();
    for (const row of total) {
      expect(tokens(body), `total ${row.asset} free`).toContain(canon(row.free));
    }
  });

  test("6 person-only controls are disabled without admin and 401 over REST", async ({ page, request, browser }) => {
    const anon = await browser.newContext();
    const p = await anon.newPage();
    await p.goto("/wallet");
    await expect(p.getByRole("button", { name: "Add funds" })).toBeDisabled();
    await expect(p.getByRole("button", { name: "Reset wallet" })).toBeDisabled();
    await p.goto("/settings");
    await expect(p.getByRole("checkbox", { name: /Pay fees in BNB/ })).toBeDisabled();
    await expect(p.getByRole("button", { name: "Change holdout" })).toBeDisabled();
    await expect(p.getByRole("button", { name: "Start a new attempts count" })).toBeDisabled();
    await anon.close();

    const probes: [string, string, object][] = [
      ["PUT", "/api/settings/holdout", { holdout_pct: "10" }],
      ["PUT", "/api/settings/fees", { use_bnb: true }],
      ["POST", "/api/settings/attempts/reset", {}],
      ["PUT", "/api/settings/live-limit", { max_live_runs: 2 }],
      ["POST", "/api/wallet/top-up", { asset: "USDT", amount: "1" }],
      ["POST", "/api/wallet/reset", { balances: { USDT: "10000" } }],
      ["PUT", "/api/settings/webhook", { url: "https://hooks.example.com/secret/path" }],
    ];
    for (const [method, url, data] of probes) {
      const res = await request.fetch(url, { method, data });
      expect(res.status(), `${method} ${url} without admin`).toBe(401);
    }
    const ok = await request.put("/api/settings/webhook", {
      data: { url: "https://hooks.example.com/secret/path" },
      headers: AUTH(),
    });
    expect(ok.ok()).toBe(true);
    await page.goto(`/?token=${adminToken()}`);
    await page.goto("/settings");
    await expect(page.locator("main")).toContainText("hooks.example.com");
    expect(await page.locator("main").innerText()).not.toContain("/secret/path");
    await request.delete("/api/settings/webhook", { headers: AUTH() });
  });

  test("7 CSV export equals the shown rows", async ({ page }) => {
    await page.goto("/orders");
    await page.getByRole("tab", { name: "Trade history" }).click();
    const table = page.getByRole("table", { name: "Trade history" });
    const shown = await table.getByRole("row").count();
    const [download] = await Promise.all([
      page.waitForEvent("download"),
      page.getByRole("button", { name: "Export CSV" }).click(),
    ]);
    const path = await download.path();
    const csv = readFileSync(path, "utf8").trim().split(/\r?\n/);
    expect(csv.length - 1, "csv data rows vs shown rows").toBe(shown - 1);
    for (const line of csv.slice(1)) {
      expect.soft(line).not.toMatch(/\d\.\d{9,}/);
    }
  });

  test("8 Spanish pages show no English leftovers and format numbers as 1.234,5", async ({ page }) => {
    await page.goto("/settings");
    await page.getByRole("radio", { name: "Español" }).check();
    const pages = ["/markets", "/spot/BTCUSDT", "/wallet", "/orders", "/alerts", "/settings"];
    const en = JSON.parse(readFileSync(join(process.cwd(), "src/i18n/en.json"), "utf8"));
    const es = JSON.parse(readFileSync(join(process.cwd(), "src/i18n/es.json"), "utf8"));
    const pairs: string[] = [];
    const walk = (a: unknown, b: unknown) => {
      if (typeof a === "string" && typeof b === "string") {
        if (a !== b && a.length >= 4 && !a.includes("{{")) pairs.push(a);
      } else if (a && b && typeof a === "object" && typeof b === "object") {
        for (const k of Object.keys(a)) {
          walk((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]);
        }
      }
    };
    walk(en, es);
    const leftovers: string[] = [];
    let numberOk = false;
    for (const path of pages) {
      await page.goto(path);
      await expect(page.locator("main")).toBeVisible();
      const lines = (await page.locator("body").innerText()).split("\n").map((l) => l.trim());
      for (const line of lines) {
        if (pairs.includes(line)) leftovers.push(`${path}: "${line}"`);
      }
      if (/\d\.\d{3},\d/.test(lines.join("\n"))) numberOk = true;
    }
    console.log(leftovers.join("\n"));
    expect(leftovers).toEqual([]);
    expect(numberOk, "a number formatted 1.234,5 on the Spanish pages").toBe(true);
    await page.goto("/settings");
    await page.getByRole("radio", { name: "English" }).check();
  });

  test("8b axe finds 0 violations on all six pages in both themes", async ({ page }) => {
    const pages = ["/markets", "/spot/BTCUSDT", "/wallet", "/orders", "/alerts", "/settings"];
    for (const path of pages) {
      await page.goto(path);
      await expect(page.locator("main")).toBeVisible();
      const light = await new AxeBuilder({ page }).analyze();
      expect(light.violations.map((v) => v.id), `${path} light`).toEqual([]);
      await page.getByRole("button", { name: /^Theme:/ }).click();
      const dark = await new AxeBuilder({ page }).analyze();
      expect(dark.violations.map((v) => v.id), `${path} dark`).toEqual([]);
      await page.getByRole("button", { name: /^Theme:/ }).click();
    }
  });

  test("8c keyboard: the confirm dialog closes on Escape and focus returns to the submit button", async ({ page }) => {
    await page.goto("/settings");
    await page.getByRole("checkbox", { name: "Ask before placing an order" }).check();
    await page.goto("/spot/BTCUSDT");
    const form = page.getByRole("form", { name: /Buy Limit order/ });
    await form.getByLabel(/^Price/).fill("1000");
    await form.getByLabel(/^Quantity/).fill("0.02");
    const submit = page.getByRole("button", { name: "Buy BTC" });
    await submit.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    const focused = await page.evaluate(() => document.activeElement?.textContent ?? "");
    expect(focused, "focus returns to the submit button").toContain("Buy BTC");
    await page.goto("/settings");
    await page.getByRole("checkbox", { name: "Ask before placing an order" }).uncheck();
  });
});
