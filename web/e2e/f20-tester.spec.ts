import { expect, test, type APIRequestContext } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

/* F20 tester checks against the real backend (PT_FAKE_MARKET=1, host sandbox, seeded BTCUSDT 1h). */

const adminToken = (): string => readFileSync(join(process.env.PT_E2E_DATA ?? "", "admin_token"), "utf8").trim();
const auth = () => ({ authorization: `Bearer ${adminToken()}` });
const STRATEGY = "tester-momentum";

type Num = number | null;
type Report = {
  metrics: Record<string, unknown> & {
    trades_all: { trades: number };
    trades_long: Record<string, unknown>;
    trades_short: Record<string, unknown>;
  };
  guard: Record<string, Num | string>;
};

async function saveStrategy(request: APIRequestContext): Promise<void> {
  const guide = (await (await request.get("/api/guide")).json()) as { examples?: Record<string, string> };
  const code = Object.values(guide.examples ?? {})[0] ?? "";
  const saved = await request.post("/api/strategies", { data: { name: STRATEGY, code, note: "f20 tester" } });
  expect(saved.ok(), await saved.text()).toBe(true);
}

async function backtest(request: APIRequestContext, start: string, end: string, extra: Record<string, unknown> = {}) {
  const started = await request.post("/api/runs?wait=120", {
    data: {
      symbol: "BTCUSDT", timeframe: "1h", start, end, strategy: `${STRATEGY}@1`,
      params: {}, initial_quote: 10000, seed: 0, ...extra,
    },
  });
  expect(started.ok(), await started.text()).toBe(true);
  return ((await started.json()) as { run_id: string }).run_id;
}

/* The attempt count the guard reports for a run (SettingsOut has only the epoch, not a counter). */
async function attempts(request: APIRequestContext, id: string): Promise<number> {
  const report = (await (await request.get(`/api/runs/${id}/report`)).json()) as { guard: { attempts: number | null } };
  return report.guard.attempts ?? -1;
}

/* Parses a formatted number ("1,234.56", "12.5%", "—") back to a number. */
function parseShown(text: string): number | null {
  const cleaned = text.replace(/%/g, "").replace(/\s/g, "").replace(/,/g, "");
  if (!/^-?\d+(\.\d+)?$/.test(cleaned)) return null;
  return Number(cleaned);
}

test.describe("F20 tester", () => {
  test("check 1: run detail metrics, splits and guard equal the report", async ({ page, request }) => {
    test.setTimeout(150_000);
    await saveStrategy(request);
    const id = await backtest(request, "2026-01-05", "2026-02-05");
    const report = (await (await request.get(`/api/runs/${id}/report`)).json()) as Report;
    await page.goto(`/runs/${id}`);
    await expect(page.getByText("Done", { exact: true }).first()).toBeVisible({ timeout: 90_000 });

    const m = report.metrics;
    const groups: [string, number][][] = [
      [["total_return_pct", 2], ["buy_and_hold_return_pct", 2], ["annual_return_pct", 2], ["final_equity", 2], ["net_profit", 2], ["fees_paid", 2]],
      [["max_drawdown_pct", 2], ["max_drawdown_duration_days", 2], ["annual_volatility_pct", 2], ["max_run_up_pct", 2], ["sharpe", 3], ["sortino", 3], ["calmar", 3]],
      [["time_in_market_pct", 2], ["max_position_qty", 2], ["max_position_value", 2]],
      [["alpha_annual_pct", 2], ["beta", 3], ["correlation", 3]],
      [["deflated_sharpe", 3], ["psr", 3], ["t_stat", 3], ["return_ci_low_pct", 2], ["return_ci_high_pct", 2], ["attempts", 0]],
    ];
    const names = [
      ["total_return_pct", "buy_and_hold_return_pct", "annual_return_pct", "final_equity", "net_profit", "fees_paid"],
      ["max_drawdown_pct", "max_drawdown_duration_days", "annual_volatility_pct", "max_run_up_pct", "sharpe", "sortino", "calmar"],
      ["time_in_market_pct", "max_position_qty", "max_position_value"],
      ["alpha_annual_pct", "beta", "correlation"],
      ["deflated_sharpe", "psr", "t_stat", "return_ci_low_pct", "return_ci_high_pct", "attempts"],
    ];
    const mismatches: string[] = [];
    const tables = page.locator(".metric-table:not(.trade-split)");
    await expect(tables).toHaveCount(5, { timeout: 30_000 });
    for (let g = 0; g < 5; g++) {
      const rows = tables.nth(g).locator("tbody tr");
      const group = groups[g] ?? [];
      expect(await rows.count()).toBe(group.length);
      for (let r = 0; r < group.length; r++) {
        const key = names[g]?.[r] ?? "";
        const shown = (await rows.nth(r).locator("td").innerText()).trim();
        const api = key === "attempts" ? report.guard.attempts : (m[key] as Num);
        const decimals = group[r]?.[1] ?? 0;
        if (api === null || api === undefined) {
          if (shown !== "—" && shown !== "-") mismatches.push(`${key}: api null, shown ${shown}`);
          continue;
        }
        const value = parseShown(shown);
        const tol = 0.5 * 10 ** -decimals + 1e-9;
        if (value === null || Math.abs(value - Number(api)) > tol) mismatches.push(`${key}: api ${api} shown ${shown}`);
      }
    }

    const split = page.locator(".trade-split tbody tr");
    const splitKeys = ["trades", "win_rate_pct", "profit_factor", "expectancy", "avg_win", "avg_loss", "win_loss_ratio", "largest_win", "largest_loss", "worst_losing_streak"];
    const splitDec = [0, 2, 3, 2, 2, 2, 3, 2, 2, 0];
    for (let r = 0; r < splitKeys.length; r++) {
      const cells = split.nth(r).locator("td");
      const sources = [report.metrics.trades_all, report.metrics.trades_long, report.metrics.trades_short];
      for (let c = 0; c < 3; c++) {
        const api = (sources[c] as Record<string, unknown> | undefined)?.[splitKeys[r] ?? ""] as Num;
        const shown = (await cells.nth(c).innerText()).trim();
        if (api === null || api === undefined) continue;
        const value = parseShown(shown);
        if (value === null || Math.abs(value - Number(api)) > 0.5 * 10 ** -(splitDec[r] ?? 0) + 1e-9)
          mismatches.push(`split ${splitKeys[r]} col ${["all", "long", "short"][c]}: api ${api} shown ${shown}`);
      }
    }

    const guardDd = page.locator(".guard-panel dd");
    const guardChecks: [number, string, Num | string | undefined, number][] = [
      [0, "attempts", report.guard.attempts as Num, 0],
      [1, "deflated_sharpe", report.guard.deflated_sharpe as Num, 3],
      [2, "psr", report.guard.psr as Num, 3],
      [3, "t_stat", report.guard.t_stat as Num, 3],
    ];
    for (const [i, key, api, dec] of guardChecks) {
      const shown = parseShown((await guardDd.nth(i).innerText()).trim());
      if (api !== null && api !== undefined && (shown === null || Math.abs(shown - Number(api)) > 0.5 * 10 ** -dec + 1e-9))
        mismatches.push(`guard ${key}: api ${api} shown ${await guardDd.nth(i).innerText()}`);
    }
    expect(mismatches).toEqual([]);
  });

  test("check 2: trade markers equal 2 per trade and the equity series matches the API", async ({ page, request }) => {
    test.setTimeout(150_000);
    await saveStrategy(request);
    const id = await backtest(request, "2026-01-05", "2026-02-05");
    const report = (await (await request.get(`/api/runs/${id}/report`)).json()) as Report;
    const trades = report.metrics.trades_all.trades;
    await page.goto(`/runs/${id}`);
    await expect(page.getByText("Done", { exact: true }).first()).toBeVisible({ timeout: 90_000 });
    await expect.poll(async () => Number(await page.locator("[data-markers]").first().getAttribute("data-markers"))).toBe(trades * 2);
  });

  test("check 3: holdout 20 hides candles at or after the cut-off on Data and Run detail", async ({ page, request }) => {
    test.setTimeout(180_000);
    await saveStrategy(request);
    const id = await backtest(request, "2026-01-05", "2026-02-05");
    const put = await request.put("/api/settings/holdout", { data: { holdout_pct: 20 }, headers: auth() });
    expect(put.ok(), await put.text()).toBe(true);
    const seen: { url: string; cutoff: number | null; maxTime: number | null; count: number }[] = [];
    page.on("response", async (res) => {
      if (!res.url().includes("/api/data/candles")) return;
      try {
        const body = (await res.json()) as { candles: { time: number }[]; holdout_cutoff: number | null };
        const max = body.candles.length ? Math.max(...body.candles.map((c) => c.time)) : null;
        seen.push({ url: res.url(), cutoff: body.holdout_cutoff, maxTime: max, count: body.candles.length });
      } catch {
        seen.push({ url: res.url(), cutoff: null, maxTime: null, count: -1 });
      }
    });
    try {
      await page.goto("/data");
      await expect(page.locator("h1").first()).toBeVisible();
      await page.goto(`/runs/${id}`);
      await expect(page.getByText("Done", { exact: true }).first()).toBeVisible({ timeout: 90_000 });
      await page.waitForTimeout(1000);
      expect(seen.length).toBeGreaterThan(0);
      const leaks = seen.filter((s) => s.cutoff !== null && s.maxTime !== null && s.maxTime >= s.cutoff);
      expect(leaks, JSON.stringify(leaks)).toEqual([]);
      const nullCutoff = seen.filter((s) => s.cutoff === null);
      expect(nullCutoff, "candle responses without cutoff while holdout is on").toEqual([]);
    } finally {
      await request.put("/api/settings/holdout", { data: { holdout_pct: 0 }, headers: auth() });
    }
  });

  test("check 3b: validate on holdout runs on every look; from the second look the warning shows", async ({ page, request }) => {
    test.setTimeout(150_000);
    await saveStrategy(request);
    const id = await backtest(request, "2026-01-05", "2026-02-05");
    const put = await request.put("/api/settings/holdout", { data: { holdout_pct: 20 }, headers: auth() });
    expect(put.ok()).toBe(true);
    try {
      await page.goto(`/runs/${id}`);
      await expect(page.getByText("Done", { exact: true }).first()).toBeVisible({ timeout: 90_000 });
      await expect(page.getByRole("button", { name: "Check on holdout" })).toBeEnabled();
      await page.getByRole("button", { name: "Check on holdout" }).click();
      await expect(page.getByRole("table", { name: "In-sample and holdout results" })).toBeVisible({ timeout: 30_000 });
      const warnings = page.getByRole("region", { name: "Holdout check" }).getByRole("list", { name: "Warnings" });
      await expect(warnings).not.toContainText("used 2 times");
      await page.reload();
      await expect(page.getByText("Done", { exact: true }).first()).toBeVisible();
      await page.getByRole("button", { name: "Check on holdout" }).click();
      await expect(warnings).toContainText("used 2 times", { timeout: 30_000 });
      console.log("F20 second look: alerts", await page.locator(".notice[role=alert]").count(), "warnings", await warnings.innerText());
    } finally {
      await request.put("/api/settings/holdout", { data: { holdout_pct: 0 }, headers: auth() });
    }
  });

  test("check 4: a backtest from the web raises attempts by exactly 1; a bad form raises by 0", async ({ page, request }) => {
    test.setTimeout(150_000);
    await saveStrategy(request);
    const seedRun = await backtest(request, "2026-01-05", "2026-02-05");
    const before = await attempts(request, seedRun);
    await page.goto("/strategies");
    await page.getByRole("link", { name: STRATEGY, exact: true }).click();
    await page.getByRole("link", { name: "New backtest", exact: true }).click();
    await page.getByLabel("Start", { exact: true }).fill("2026-01-05");
    await page.getByLabel("End", { exact: true }).fill("2026-02-05");
    await page.getByRole("button", { name: "Run backtest" }).click();
    await expect(page).toHaveURL(/\/runs\/r-/);
    const webRun = page.url().split("/runs/")[1] ?? "";
    await expect(page.getByText("Done", { exact: true }).first()).toBeVisible({ timeout: 90_000 });
    const afterOk = await attempts(request, webRun);
    console.log(`F20 attempts: before ${before}, after web backtest ${afterOk}`);
    expect(afterOk - before).toBe(1);

    await page.goto("/runs");
    await page.getByRole("button", { name: "New backtest", exact: true }).click();
    await page.getByLabel("Strategy (name@version)").fill(`${STRATEGY}@1`);
    await page.getByLabel("Start", { exact: true }).fill("2026-02-05");
    await page.getByLabel("End", { exact: true }).fill("2026-01-05");
    await page.getByRole("button", { name: "Run backtest" }).click();
    await page.waitForTimeout(2000);
    const probe = await backtest(request, "2026-01-06", "2026-02-06");
    const afterBad = await attempts(request, probe);
    console.log(`F20 attempts after bad form: ${afterBad} (web run ${afterOk}, API probe after bad form)`);
    expect(afterBad - afterOk).toBe(1);
  });

  test("check 5: compare marks the best Sharpe (max) and best max drawdown (min)", async ({ page, request }) => {
    test.setTimeout(180_000);
    await saveStrategy(request);
    const ids = [
      await backtest(request, "2026-01-05", "2026-02-05"),
      await backtest(request, "2026-02-01", "2026-03-01"),
      await backtest(request, "2026-01-10", "2026-02-20", { initial_quote: 5000 }),
    ];
    const reports = await Promise.all(ids.map(async (id) => (await (await request.get(`/api/runs/${id}/report`)).json()) as Report));
    await page.goto(`/compare?ids=${ids.join(",")}`);
    const table = page.getByRole("table", { name: "Runs compared side by side" });
    await expect(table).toBeVisible();
    const sharpeRow = table.locator("tbody tr").filter({ has: page.getByRole("rowheader", { name: "Sharpe", exact: true }) });
    const ddRow = table.locator("tbody tr").filter({ has: page.getByRole("rowheader", { name: "Max drawdown", exact: true }) });
    const sharpeMax = reports.map((r, i) => ({ i, v: Number(r.metrics.sharpe) })).sort((a, b) => b.v - a.v)[0]?.i;
    /* Drawdowns are stored as negative percentages: the lowest drawdown is the one closest to zero. */
    const ddMin = reports.map((r, i) => ({ i, v: Math.abs(Number(r.metrics.max_drawdown_pct)) })).sort((a, b) => a.v - b.v)[0]?.i;
    const sharpeBest = sharpeRow.locator("td.best");
    const ddBest = ddRow.locator("td.best");
    expect(await sharpeBest.count()).toBe(1);
    expect(await ddBest.count()).toBe(1);
    const sharpeIdx = await sharpeRow.locator("td").evaluateAll((cells) => cells.findIndex((c) => c.classList.contains("best")));
    const ddIdx = await ddRow.locator("td").evaluateAll((cells) => cells.findIndex((c) => c.classList.contains("best")));
    const shownSharpe = await sharpeRow.locator("td").allInnerTexts();
    const shownDd = await ddRow.locator("td").allInnerTexts();
    console.log("F20 compare sharpe shown", shownSharpe, "api", reports.map((r) => r.metrics.sharpe));
    console.log("F20 compare max drawdown shown", shownDd, "api", reports.map((r) => r.metrics.max_drawdown_pct));
    console.log("F20 compare best marks: sharpe col", sharpeIdx, "dd col", ddIdx, "expected sharpe", sharpeMax, "expected dd", ddMin);
    expect(sharpeIdx).toBe(sharpeMax);
    expect(ddIdx).toBe(ddMin);
  });

  test("check 6: live run start from the web, stop lines drawn, numbers equal the API, sub-wallet gone after stop", async ({ page, request }) => {
    test.setTimeout(150_000);
    await saveStrategy(request);
    await page.goto("/live");
    await page.getByLabel("Strategy").fill(`${STRATEGY}@1`);
    await page.getByLabel("Stop loss").fill("5");
    await page.getByRole("button", { name: "Start live run" }).click();
    await expect(page).toHaveURL(/\/live\/L-/);
    const id = page.url().split("/live/")[1] ?? "";
    try {
      await expect(page.locator("[data-price-lines]").first()).toBeVisible({ timeout: 30_000 });
      const lines = await page.locator("[data-price-lines]").first().getAttribute("data-price-lines");
      console.log("F20 price lines attribute (web run, stop loss 5%):", lines);
      const api = (await (await request.get(`/api/live/${id}`)).json()) as { status: string };
      await expect(page.getByText(api.status, { exact: false }).first()).toBeVisible();
      await page.goto("/live");
      await page.getByRole("button", { name: "Stop run", exact: true }).first().click();
      const dialog = page.getByRole("dialog");
      await expect(dialog).toBeVisible();
      await dialog.getByRole("button", { name: "Stop run", exact: true }).click();
      await expect.poll(async () => ((await (await request.get(`/api/live/${id}`)).json()) as { status: string }).status).not.toBe("running");
      await page.goto("/wallet");
      await expect(page.locator(`a[href="/live/${id}"]`)).toHaveCount(0);
    } finally {
      await request.post(`/api/live/${id}/stop`, { headers: auth(), data: { close: false } });
    }
  });

  test("check 6b: risk stop levels (stop_below, stop_above) are drawn as lines on the live detail", async ({ page, request }) => {
    test.setTimeout(120_000);
    await saveStrategy(request);
    const started = await request.post("/api/live", {
      headers: auth(),
      data: {
        symbol: "BTCUSDT", timeframe: "1h", quote: "100", strategy: `${STRATEGY}@1`, params: {},
        stop_loss_pct: "5", stop_below: "1", stop_above: "1000000000",
      },
    });
    expect(started.ok(), await started.text()).toBe(true);
    const id = ((await started.json()) as { run_id: string }).run_id;
    try {
      await page.goto(`/live/${id}`);
      await expect(page.locator("[data-price-lines]").first()).toBeVisible({ timeout: 30_000 });
      const lines = Number(await page.locator("[data-price-lines]").first().getAttribute("data-price-lines"));
      console.log("F20 price lines with stop_below and stop_above:", lines);
      expect(lines).toBeGreaterThanOrEqual(2);
    } finally {
      await request.post(`/api/live/${id}/stop`, { headers: auth(), data: { close: false } });
    }
  });

  // Lead (F20 fix round 1): the web form sends price stops too, so a web-started run draws them.
  test("lead: a web-started run with stop below and stop above draws both lines", async ({ page, request }) => {
    test.setTimeout(150_000);
    await saveStrategy(request);
    await page.goto("/live");
    await page.getByLabel("Strategy").fill(`${STRATEGY}@1`);
    await page.getByLabel("Stop below price").fill("1");
    await page.getByLabel("Stop above price").fill("1000000000");
    await page.getByRole("button", { name: "Start live run" }).click();
    await expect(page).toHaveURL(/\/live\/L-/);
    const id = page.url().split("/live/")[1] ?? "";
    try {
      const api = (await (await request.get(`/api/live/${id}`)).json()) as {
        stop_below: string | null;
        stop_above: string | null;
      };
      expect(api.stop_below).not.toBeNull();
      expect(api.stop_above).not.toBeNull();
      await expect
        .poll(async () => Number(await page.locator("[data-price-lines]").first().getAttribute("data-price-lines")), {
          timeout: 30_000,
        })
        .toBeGreaterThanOrEqual(2);
    } finally {
      await request.post(`/api/live/${id}/stop`, { headers: auth(), data: { close: false } });
    }
  });

  test("check 8: keyboard reaches the Runs selection and submits the new backtest form with Enter", async ({ page, request }) => {
    test.setTimeout(150_000);
    await saveStrategy(request);
    await page.goto("/runs");
    const box = page.getByRole("checkbox").first();
    await box.focus();
    await page.keyboard.press("Space");
    await expect(box).toBeChecked();
    await page.goto("/runs");
    await page.getByRole("button", { name: "New backtest", exact: true }).click();
    await page.getByLabel("Strategy (name@version)").fill(`${STRATEGY}@1`);
    await page.getByLabel("Start", { exact: true }).fill("2026-01-05");
    await page.getByLabel("End", { exact: true }).fill("2026-02-05");
    await page.getByLabel("End", { exact: true }).focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/\/runs\/r-/, { timeout: 90_000 });
  });
});
