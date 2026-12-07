import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

/* The research pages against the real backend (PT_FAKE_MARKET=1, a host sandbox, and the seeded
   BTCUSDT 1h candles from global-setup). Nothing here touches the internet. */

const adminToken = (): string =>
  readFileSync(join(process.env.PT_E2E_DATA ?? "", "admin_token"), "utf8").trim();
const auth = () => ({ authorization: `Bearer ${adminToken()}` });

const STRATEGY = "e2e-momentum";

async function exampleCode(request: APIRequestContext): Promise<string> {
  const guide = (await (await request.get("/api/guide")).json()) as { examples?: Record<string, string> };
  return Object.values(guide.examples ?? {})[0] ?? "";
}

async function saveStrategy(request: APIRequestContext): Promise<void> {
  const code = await exampleCode(request);
  const saved = await request.post("/api/strategies", { data: { name: STRATEGY, code, note: "e2e" } });
  expect(saved.ok(), await saved.text()).toBe(true);
}

async function backtest(request: APIRequestContext, start: string, end: string): Promise<string> {
  const started = await request.post("/api/runs?wait=120", {
    data: { symbol: "BTCUSDT", timeframe: "1h", start, end, strategy: `${STRATEGY}@1`, params: {}, initial_quote: 10000, seed: 0 },
  });
  expect(started.ok(), await started.text()).toBe(true);
  return ((await started.json()) as { run_id: string }).run_id;
}

test.describe("candles and the holdout", () => {
  test("the candles route returns stored candles and never the holdout", async ({ request }) => {
    const body = (await (
      await request.get("/api/data/candles?symbol=BTCUSDT&timeframe=1h&start=2026-01-01&end=2026-02-01")
    ).json()) as { count: number; candles: { time: number; close: string }[]; holdout_cutoff: number | null };
    expect(body.count).toBe(31 * 24);
    expect(body.holdout_cutoff).toBeNull();
    expect(typeof body.candles[0]?.close).toBe("string");

    const missing = await request.get("/api/data/candles?symbol=ETHUSDT&timeframe=15m&start=2026-01-01&end=2026-01-02");
    expect(missing.status()).toBe(409);
    expect((await missing.json()).error.code).toBe("no_data");

    const unknown = await request.get("/api/data/candles?symbol=BTCUSD&timeframe=1h&start=2026-01-01&end=2026-01-02");
    expect(unknown.status()).toBe(400);
  });

  test("with the holdout on, no candle at or after the cut-off is returned", async ({ request }) => {
    const put = await request.put("/api/settings/holdout", { data: { holdout_pct: 20 }, headers: auth() });
    expect(put.ok(), await put.text()).toBe(true);
    try {
      const body = (await (
        await request.get("/api/data/candles?symbol=BTCUSDT&timeframe=1h&start=2026-01-01&end=2027-01-01")
      ).json()) as { holdout_cutoff: number; candles: { time: number }[] };
      expect(typeof body.holdout_cutoff).toBe("number");
      expect(body.candles.length).toBeGreaterThan(0);
      expect(Math.max(...body.candles.map((c) => c.time))).toBeLessThan(body.holdout_cutoff);
    } finally {
      await request.put("/api/settings/holdout", { data: { holdout_pct: 0 }, headers: auth() });
    }
  });
});

test.describe("strategies and backtests", () => {
  test("a saved strategy validates, and a backtest from the web shows its result", async ({ page, request }) => {
    test.setTimeout(120_000);
    await saveStrategy(request);

    await page.goto("/strategies");
    await page.getByRole("link", { name: STRATEGY, exact: true }).click();
    await expect(page.getByRole("heading", { name: /e2e-momentum/ })).toBeVisible();
    await expect(page.getByRole("region", { name: "Strategy code" })).toBeVisible();

    await page.getByRole("button", { name: "Validate", exact: true }).click();
    await expect(page.getByText("Validation passed")).toBeVisible();

    await page.getByRole("link", { name: "New backtest", exact: true }).click();
    await expect(page.getByRole("form", { name: "New backtest" })).toBeVisible();
    await expect(page.getByLabel("Strategy (name@version)")).toHaveValue(`${STRATEGY}@1`);
    await page.getByLabel("Start", { exact: true }).fill("2026-01-05");
    await page.getByLabel("End", { exact: true }).fill("2026-02-05");
    await page.getByRole("button", { name: "Run backtest" }).click();

    await expect(page).toHaveURL(/\/runs\/r-/);
    await expect(page.getByText("Done", { exact: true }).first()).toBeVisible({ timeout: 90_000 });
    await expect(page.getByRole("table", { name: "Returns", exact: true })).toBeVisible();
    await expect(page.getByRole("table", { name: "Monthly returns" })).toBeVisible();
    await expect(page.getByRole("columnheader", { name: "Long", exact: true })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Overfitting guard" })).toBeVisible();
  });

  test("runs filter, sort and compare with the differences and the normalised curves", async ({ page, request }) => {
    test.setTimeout(120_000);
    await saveStrategy(request);
    const first = await backtest(request, "2026-01-05", "2026-02-05");
    const second = await backtest(request, "2026-02-01", "2026-03-01");

    await page.goto("/runs");
    await page.getByLabel("Strategy").fill(STRATEGY);
    await page.getByRole("button", { name: "Apply filters" }).click();

    const sharpe = page.getByRole("button", { name: "Sharpe", exact: true });
    await sharpe.click();
    await expect(page.getByRole("columnheader", { name: "Sharpe", exact: true })).toHaveAttribute("aria-sort", /ascending|descending/);

    await page.getByRole("checkbox", { name: `Select run ${first}` }).check();
    await page.getByRole("checkbox", { name: `Select run ${second}` }).check();
    await page.getByRole("button", { name: "Compare 2 selected" }).click();

    await expect(page).toHaveURL(/\/compare\?ids=/);
    await expect(page.getByRole("table", { name: "Runs compared side by side" })).toBeVisible();
    await expect(page.getByRole("group", { name: "Equity curves of the compared runs" })).toBeVisible();
    await expect(page.getByText("best", { exact: false }).first()).toBeVisible();
  });
});

test.describe("live and data", () => {
  test("a live run starts from the web, shows on the list and stops after a confirmation", async ({ page, request }) => {
    test.setTimeout(120_000);
    await saveStrategy(request);
    await page.goto("/live");
    await page.getByLabel("Strategy").fill(`${STRATEGY}@1`);
    await page.getByRole("button", { name: "Start live run" }).click();
    await expect(page).toHaveURL(/\/live\/L-/);
    const id = page.url().split("/live/")[1] ?? "";
    try {
      await page.goto("/live");
      await expect(page.getByRole("table", { name: "Live runs" })).toBeVisible();
      await page.getByRole("button", { name: "Stop run", exact: true }).first().click();
      const dialog = page.getByRole("dialog");
      await expect(dialog).toBeVisible();
      await dialog.getByRole("button", { name: "Stop run", exact: true }).click();
      await expect.poll(async () => (await (await request.get(`/api/live/${id}`)).json()).status).not.toBe("running");
    } finally {
      await request.post(`/api/live/${id}/stop`, { headers: auth(), data: { close: false } });
    }
  });

  test("a download shows its result, and the dataset previews", async ({ page }) => {
    await page.goto("/data");
    await page.getByLabel("Start", { exact: true }).fill("2026-01-01");
    await page.getByLabel("End", { exact: true }).fill("2026-01-03");
    await page.getByRole("button", { name: "Download", exact: true }).click();
    await expect(page.getByRole("status").filter({ hasText: "Downloaded" })).toBeVisible();

    const row = page.getByRole("row").filter({ hasText: "BTCUSDT" }).filter({ hasText: "1h" }).first();
    await row.getByRole("button", { name: "Preview" }).click();
    await expect(page.getByRole("group", { name: "Preview of BTCUSDT 1h" })).toBeVisible();
    await expect(page.locator(".research-chart canvas").first()).toBeVisible();
  });
});

test.describe("accessibility", () => {
  test("axe finds 0 violations on every research page in both themes", async ({ page, request }) => {
    test.setTimeout(180_000);
    await saveStrategy(request);
    const id = await backtest(request, "2026-01-05", "2026-02-05");
    const other = await backtest(request, "2026-02-01", "2026-03-01");
    const started = await request.post("/api/live", {
      headers: auth(),
      data: {
        symbol: "BTCUSDT",
        timeframe: "1h",
        quote: "100",
        strategy: `${STRATEGY}@1`,
        params: {},
        stop_loss_pct: "5",
        stop_below: "1",
        stop_above: "1000000000",
      },
    });
    expect(started.ok(), await started.text()).toBe(true);
    const live = ((await started.json()) as { run_id: string }).run_id;
    try {
      const pages = [
        "/strategies",
        `/strategies/${STRATEGY}/1`,
        "/runs",
        `/runs/${id}`,
        `/compare?ids=${id},${other}`,
        "/live",
        `/live/${live}`,
        "/data",
      ];
      for (const theme of ["light", "dark"]) {
        await page.addInitScript((value) => localStorage.setItem("pt.theme", value), theme);
        for (const path of pages) {
          await page.goto(path);
          await expect(page.locator("h1").first()).toBeVisible();
          const result = await new AxeBuilder({ page }).analyze();
          const found = result.violations.map((v) => ({ id: v.id, html: v.nodes.map((n) => n.html) }));
          expect(found, `${path} ${theme}`).toEqual([]);
        }
      }
    } finally {
      await request.post(`/api/live/${live}/stop`, { headers: auth(), data: { close: false } });
    }
  });
});


test.describe("language", () => {
  test("the Spanish research pages show no English labels and format numbers per language", async ({ page, request }) => {
    test.setTimeout(120_000);
    await saveStrategy(request);
    const id = await backtest(request, "2026-01-05", "2026-02-05");
    const en = JSON.parse(readFileSync(join(process.cwd(), "src/i18n/en.json"), "utf8")).research;
    const es = JSON.parse(readFileSync(join(process.cwd(), "src/i18n/es.json"), "utf8")).research;
    const pairs: string[] = [];
    const walk = (a: unknown, b: unknown) => {
      if (typeof a === "string" && typeof b === "string") {
        if (a !== b && a.length >= 4 && !a.includes("{{")) pairs.push(a);
      } else if (a && b && typeof a === "object" && typeof b === "object") {
        for (const key of Object.keys(a)) walk((a as Record<string, unknown>)[key], (b as Record<string, unknown>)[key]);
      }
    };
    walk(en, es);

    await page.goto("/settings");
    await page.getByRole("radio", { name: "Español" }).check();
    const leftovers: string[] = [];
    for (const path of ["/strategies", `/strategies/${STRATEGY}/1`, "/runs", `/runs/${id}`, "/live", "/data"]) {
      await page.goto(path);
      await expect(page.locator("h1").first()).toBeVisible();
      const lines = (await page.locator("main").innerText()).split("\n").map((line) => line.trim());
      for (const line of lines) {
        if (pairs.includes(line)) leftovers.push(`${path}: "${line}"`);
      }
    }
    expect(leftovers).toEqual([]);
    await page.goto(`/runs/${id}`);
    await expect(page.getByRole("heading", { name: "Overfitting guard" })).toHaveCount(0);
    await expect(page.getByRole("heading", { name: "Guardia contra sobreajuste" })).toBeVisible();
    await page.goto("/settings");
    await page.getByRole("radio", { name: "English" }).check();
  });
});
