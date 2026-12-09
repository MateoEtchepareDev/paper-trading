/* F24: Yahoo stocks against the real backend with the offline market (PT_FAKE_MARKET: Yahoo bars
   are generated, nothing reaches the network). The person adds a ticker on the Data page, downloads
   SPY daily bars, sees the ETF badge and the Yahoo venue, backtests SPY from the form, and axe finds
   no violations on the Data page in both themes. */
import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";

const STRATEGY = "e2e-f24";
const CODE = `from pt_sdk import Context, Strategy


class HoldSpy(Strategy):
    warmup = 2

    def on_candle(self, ctx: Context) -> None:
        if ctx.position == 0:
            ctx.buy(percent=100)
`;

async function openData(page: Page): Promise<void> {
  await page.goto("/data");
  await expect(page.getByRole("heading", { name: "Data", exact: true })).toBeVisible();
}

test("a Yahoo ticker is added, downloaded, badged and backtested", async ({ page, request }) => {
  test.setTimeout(180_000);
  const saved = await request.post("/api/strategies", { data: { name: STRATEGY, code: CODE, note: "f24" } });
  expect(saved.ok(), await saved.text()).toBe(true);

  await openData(page);
  const add = page.getByRole("form", { name: "Add a Yahoo symbol" });
  await add.getByLabel("Yahoo ticker").fill("amd");
  await add.getByRole("button", { name: "Add symbol", exact: true }).click();
  await expect(add.getByRole("status")).toHaveText("AMD added as Stock.");

  const download = page.getByRole("form", { name: "Download candles" });
  await download.getByLabel("Symbol", { exact: true }).fill("SPY");
  await expect(download.locator(".asset-badge")).toHaveText("ETF");
  await download.locator("select").selectOption("1d");
  await download.getByLabel("Start", { exact: true }).fill("2026-01-05");
  await download.getByLabel("End", { exact: true }).fill("2026-01-12");
  await download.getByRole("button", { name: "Download", exact: true }).click();
  await expect(download.getByRole("status")).toContainText("Downloaded", { timeout: 60_000 });

  const row = page.getByRole("row").filter({ hasText: "SPY" }).first();
  await expect(row).toContainText("yahoo");
  await expect(row.locator(".asset-badge")).toHaveText("ETF");

  await page.goto(`/runs?strategy=${STRATEGY}%401&symbol=SPY&timeframe=1d`);
  const toggle = page.getByRole("button", { name: "New backtest", exact: true });
  if ((await toggle.getAttribute("aria-expanded")) !== "true") {
    await toggle.click();
  }
  const form = page.getByRole("form", { name: "New backtest" });
  await form.getByLabel("Start", { exact: true }).fill("2026-01-05");
  await form.getByLabel("End", { exact: true }).fill("2026-01-12");
  await form.getByRole("button", { name: "Run backtest" }).click();
  await expect(page).toHaveURL(/\/runs\/r-[0-9a-f]+$/, { timeout: 60_000 });
});

test("axe finds 0 violations on the Data page in both themes", async ({ page }) => {
  test.setTimeout(120_000);
  const failures: string[] = [];
  for (const theme of ["light", "dark"]) {
    await page.goto("/");
    await page.evaluate((value) => localStorage.setItem("pt.theme", value), theme);
    await openData(page);
    const result = await new AxeBuilder({ page }).analyze();
    for (const violation of result.violations) {
      failures.push(`${theme} ${violation.id}: ${violation.nodes.map((n) => n.html.slice(0, 160)).join(" | ")}`);
    }
  }
  expect(failures).toEqual([]);
});
