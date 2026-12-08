/* F22: a parameter sweep from the web form against the real backend (offline fake market, the seeded
   BTCUSDT 1h candles). A small grid is started from the strategy page, watched to done, and its
   table and heatmap equal GET /api/sweeps/{id}. A heatmap cell opens its run. Axe finds no
   violations on the sweep page in both themes, and the Spanish page shows no English labels. */
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

const STRATEGY = "e2e-sweep";
const CODE = `from pt_sdk import Context, Strategy


class SmaCross(Strategy):
    params = {"fast": 10, "slow": 30, "risk_pct": 95.0}
    warmup = 30

    def on_candle(self, ctx: Context) -> None:
        fast = ctx.close[-self.p.fast :].mean()
        slow = ctx.close[-self.p.slow :].mean()
        if fast > slow and ctx.position == 0:
            ctx.buy(percent=self.p.risk_pct)
        elif fast < slow and ctx.position > 0:
            ctx.sell(percent=100)
`;

type Cell = number | null;
interface SweepView {
  status: string;
  table: { run_id: string; params: Record<string, number>; score: number | null; total_return_pct: number | null }[];
  heatmap: { x: { name: string; values: number[] }; y: { name: string; values: number[] }; cells: Cell[][] };
  warnings: { code: string }[];
}

/* The UI shows a percent with two decimals, grouped, as the browser's en-US format does. */
const percent = (value: number): string => `${value.toLocaleString("en-US", { maximumFractionDigits: 2 })}%`;

async function viewOf(request: APIRequestContext, id: string): Promise<SweepView> {
  const response = await request.get(`/api/sweeps/${encodeURIComponent(id)}`);
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as SweepView;
}

async function openSweep(page: Page, id: string): Promise<void> {
  await page.goto(`/sweeps/${encodeURIComponent(id)}`);
  await expect(page.getByRole("heading", { level: 1, name: /Parameter sweep/ })).toBeVisible();
}

test("a sweep started from the form runs to done, and its table and heatmap equal the API", async ({ page, request }) => {
  test.setTimeout(240_000);
  const saved = await request.post("/api/strategies", { data: { name: STRATEGY, code: CODE, note: "f22 sweep" } });
  expect(saved.ok(), await saved.text()).toBe(true);

  await page.goto(`/strategies/${STRATEGY}/1`);
  await page.getByRole("link", { name: "Sweep parameters", exact: true }).click();
  await expect(page.getByRole("heading", { name: "New parameter sweep" })).toBeAttached();

  // Two parameters, two values each: four combinations, each one an attempt.
  await page.getByRole("checkbox", { name: "Sweep fast" }).check();
  await page.getByLabel("Value 1 of fast", { exact: true }).fill("5");
  await page.getByRole("button", { name: "Add a value to fast" }).click();
  await page.getByLabel("Value 2 of fast", { exact: true }).fill("10");
  await page.getByRole("checkbox", { name: "Sweep slow" }).check();
  await page.getByLabel("Value 1 of slow", { exact: true }).fill("20");
  await page.getByRole("button", { name: "Add a value to slow" }).click();
  await page.getByLabel("Value 2 of slow", { exact: true }).fill("30");
  await expect(page.getByText(/^4 combinations/)).toBeVisible();

  await page.getByRole("button", { name: "Start sweep" }).click();
  await expect(page).toHaveURL(/\/sweeps\/S-[0-9a-f]+$/, { timeout: 30_000 });
  const id = decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");

  await expect(page.locator("dd", { hasText: "Done" })).toBeVisible({ timeout: 180_000 });
  const api = await viewOf(request, id);
  expect(api.status).toBe("done");
  expect(api.table).toHaveLength(4);

  // Every run of the table is listed with its total return.
  for (const row of api.table) {
    const line = page.locator("tr", { has: page.getByRole("link", { name: row.run_id, exact: true }) });
    await expect(line).toBeVisible();
    if (row.total_return_pct !== null) {
      await expect(line).toContainText(percent(row.total_return_pct));
    }
  }

  // Every heatmap cell has the API's value, or is an empty cell when there is no result.
  const { x, y, cells } = api.heatmap;
  for (const [yi, yValue] of y.values.entries()) {
    for (const [xi, xValue] of x.values.entries()) {
      const place = `${x.name} ${xValue}, ${y.name} ${yValue}`;
      const value = cells[yi]?.[xi] ?? null;
      if (value === null) {
        await expect(page.getByRole("cell", { name: `${place}: no result (the run failed or did not finish)` })).toBeVisible();
      } else {
        await expect(page.getByRole("link", { name: `${place}: ${percent(value)}` })).toBeVisible();
      }
    }
  }

  // A cell with a result opens the run it came from.
  // Four runs on a two-by-two grid: each cell is one run.
  const target = api.table[0]!;
  const place = `fast ${target.params.fast}, slow ${target.params.slow}`;
  const cell = page.getByRole("link", { name: `${place}: ${percent(target.score ?? 0)}`, exact: true });
  await expect(cell).toHaveAttribute("href", `/runs/${target.run_id}`);
  await cell.click();
  await expect(page).toHaveURL(new RegExp(`/runs/${target.run_id}$`));
  await page.goBack();
  await expect(page.getByRole("heading", { level: 1, name: /Parameter sweep/ })).toBeVisible();

  // The sweep is listed with the others.
  await page.goto("/sweeps");
  await expect(page.getByRole("link", { name: id, exact: true })).toBeVisible();
});

test("axe finds 0 violations on the sweep page in both themes", async ({ page, request }) => {
  test.setTimeout(180_000);
  const list = (await (await request.get("/api/sweeps")).json()) as { sweeps: { sweep_id: string }[] };
  const id = list.sweeps[0]?.sweep_id ?? "";
  expect(id).not.toBe("");
  const failures: string[] = [];
  for (const theme of ["light", "dark"]) {
    await page.goto("/");
    await page.evaluate((value) => localStorage.setItem("pt.theme", value), theme);
    await openSweep(page, id);
    await expect(page.getByRole("table", { name: /for slow by fast/ })).toBeVisible();
    const result = await new AxeBuilder({ page }).analyze();
    for (const violation of result.violations) {
      failures.push(`${theme} ${violation.id}: ${violation.nodes.map((n) => n.html.slice(0, 160)).join(" | ")}`);
    }
  }
  expect(failures, "axe violations").toEqual([]);
  await page.evaluate(() => localStorage.setItem("pt.theme", "light"));
});

test("the Spanish sweep page shows no English labels", async ({ page, request }) => {
  const list = (await (await request.get("/api/sweeps")).json()) as { sweeps: { sweep_id: string }[] };
  const id = list.sweeps[0]?.sweep_id ?? "";
  await page.goto("/");
  await page.evaluate(() => localStorage.setItem("pt.language", "es"));
  await page.goto(`/sweeps/${encodeURIComponent(id)}`);
  await expect(page.getByRole("heading", { level: 1, name: /Barrido de par/ })).toBeVisible();
  const body = page.locator("main");
  for (const english of ["Progress", "Best result", "Ranked results", "Heatmap", "Done", "Cancel sweep", "Rank and colour by", "Total return"]) {
    await expect(body.getByText(english, { exact: true })).toHaveCount(0);
  }
  await expect(body.getByRole("heading", { name: /Mapa de calor/ })).toBeVisible();
  await expect(body.getByRole("heading", { name: "Resultados ordenados" })).toBeVisible();
  await page.evaluate(() => localStorage.setItem("pt.language", "en"));
});
