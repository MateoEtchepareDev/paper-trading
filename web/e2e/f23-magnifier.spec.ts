/* F23: the bar magnifier from the backtest form against the real backend (offline fake market, the
   seeded BTCUSDT 1h candles). The switch is on, the run is started and finishes, the run detail
   shows the four counts, and they equal GET /api/runs/{id}/report. Axe finds no violations on the
   form and the run detail in both themes. */
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

const STRATEGY = "e2e-f23";
const CODE = `from pt_sdk import Context, Strategy


class Alternate(Strategy):
    params = {"risk_pct": 50.0}
    warmup = 2

    def on_candle(self, ctx: Context) -> None:
        if ctx.position == 0:
            ctx.buy(percent=self.p.risk_pct)
        else:
            ctx.sell(percent=100)
`;

interface Report {
  metrics: { ambiguous_candles: number; magnifier_resolved: number; magnifier_missing: number; magnifier_still_ambiguous: number } | null;
}

async function reportOf(request: APIRequestContext, id: string): Promise<Report> {
  const response = await request.get(`/api/runs/${encodeURIComponent(id)}/report`);
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as Report;
}

async function openForm(page: Page): Promise<void> {
  await page.goto(`/runs?strategy=${STRATEGY}%401&symbol=BTCUSDT&timeframe=1h`);
  const toggle = page.getByRole("button", { name: "New backtest", exact: true });
  if ((await toggle.getAttribute("aria-expanded")) !== "true") {
    await toggle.click();
  }
  await expect(page.getByRole("form", { name: "New backtest" })).toBeVisible();
}

test("a backtest with the bar magnifier on runs, and the counts equal the API", async ({ page, request }) => {
  test.setTimeout(180_000);
  const saved = await request.post("/api/strategies", { data: { name: STRATEGY, code: CODE, note: "f23 magnifier" } });
  expect(saved.ok(), await saved.text()).toBe(true);

  await openForm(page);
  const form = page.getByRole("form", { name: "New backtest" });
  await form.getByLabel("Start", { exact: true }).fill("2026-01-02");
  await form.getByLabel("End", { exact: true }).fill("2026-01-10");
  const magnifier = form.getByRole("switch", { name: "Bar magnifier" });
  await expect(magnifier).not.toBeChecked();
  await magnifier.check();
  await expect(magnifier).toBeChecked();
  await form.getByRole("button", { name: "Run backtest" }).click();

  await expect(page).toHaveURL(/\/runs\/r-[0-9a-f]+$/, { timeout: 60_000 });
  const id = decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");
  const detail = `/api/runs/${encodeURIComponent(id)}`;
  await expect
    .poll(async () => ((await (await request.get(detail)).json()) as { status: string }).status, { timeout: 120_000 })
    .toBe("done");
  const run = (await (await request.get(detail)).json()) as { request: { bar_magnifier: boolean } };
  expect(run.request.bar_magnifier).toBe(true);

  const panel = page.getByRole("region", { name: "Bar magnifier" });
  await expect(panel).toContainText("On:", { timeout: 60_000 });
  const api = await reportOf(request, id);
  expect(api.metrics).not.toBeNull();
  const counts = [
    api.metrics!.ambiguous_candles,
    api.metrics!.magnifier_resolved,
    api.metrics!.magnifier_missing,
    api.metrics!.magnifier_still_ambiguous,
  ];
  const shown = await panel.locator("dd").allTextContents();
  expect(shown).toEqual(counts.map(String));
});

test("axe finds 0 violations on the form and the run detail in both themes", async ({ page, request }) => {
  test.setTimeout(180_000);
  const list = (await (await request.get("/api/runs")).json()) as { runs: { run_id: string }[] };
  const id = list.runs[0]?.run_id ?? "";
  expect(id).not.toBe("");
  const failures: string[] = [];
  for (const theme of ["light", "dark"]) {
    await page.goto("/");
    await page.evaluate((value) => localStorage.setItem("pt.theme", value), theme);
    await openForm(page);
    for (const result of [
      await new AxeBuilder({ page }).analyze(),
      await (async () => {
        await page.goto(`/runs/${encodeURIComponent(id)}`);
        await expect(page.getByRole("region", { name: "Bar magnifier" })).toBeVisible();
        return new AxeBuilder({ page }).analyze();
      })(),
    ]) {
      for (const violation of result.violations) {
        failures.push(`${theme} ${violation.id}: ${violation.nodes.map((n) => n.html.slice(0, 160)).join(" | ")}`);
      }
    }
  }
  expect(failures, "axe violations").toEqual([]);
  await page.evaluate(() => localStorage.setItem("pt.theme", "light"));
});
