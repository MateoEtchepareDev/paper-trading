/* F27 phase B: bar replay against the real backend (offline fake market, seeded BTCUSDT hourly
   candles from 2026-01-01). A replay starts at the third bar, steps three bars, and the chart shows
   exactly the revealed bars. Space plays and pauses. A market buy placed at the cursor fills on the
   next bar, and the equity on the page is the API's. Stop saves the replay as a run of kind replay.
   Spanish labels are shown, and axe finds no violations in both themes. */
import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

interface ReplayFillRow {
  time: number;
  side: string;
  quantity: string;
  price: string;
  fee: string;
  fee_asset: string;
  order_id: number;
}

interface FillsState {
  revealed: number;
  time: number | null;
  fills: ReplayFillRow[];
}

async function fillsOf(request: APIRequestContext, id: string): Promise<FillsState> {
  const response = await request.get(`/api/replay/${id}/fills`);
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as FillsState;
}

interface ReplayState {
  replay_id: string;
  status: string;
  revealed: number;
  equity: string | null;
  fills: number;
  run_id: string | null;
}

async function replayOf(request: APIRequestContext, id: string): Promise<ReplayState> {
  const response = await request.get(`/api/replay/${id}`);
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()) as ReplayState;
}

async function startAtThirdBar(page: Page): Promise<string> {
  await page.goto("/replay");
  await page.getByLabel("Symbol").fill("BTCUSDT");
  await page.getByLabel("Timeframe").selectOption("1h");
  await page.getByLabel("Range from (UTC)").fill("2026-01-01T00:00");
  await page.getByLabel("Start at (UTC, optional)").fill("2026-01-01T02:00");
  await page.getByRole("button", { name: "Start replay", exact: true }).click();
  await expect(page).toHaveURL(/[?&]replay=/);
  return new URL(page.url()).searchParams.get("replay") ?? "";
}

test.describe.configure({ mode: "serial" });

test("a replay starts at the third bar, steps, plays, fills an order, and is saved as a run", async ({
  page,
  request,
}) => {
  test.setTimeout(180_000);
  const id = await startAtThirdBar(page);
  const chart = page.locator(".replay-chart");
  await expect(chart).toHaveAttribute("data-bars", "3");
  await expect(page.getByTestId("replay-progress")).toContainText("Bar 3 of");

  const step = page.getByRole("button", { name: "Step", exact: true });
  for (let i = 0; i < 3; i += 1) {
    await step.click();
    await expect.poll(async () => (await replayOf(request, id)).revealed).toBe(3 + i + 1);
  }
  await expect(chart).toHaveAttribute("data-bars", "6");
  await expect(page.getByTestId("replay-progress")).toContainText("Bar 6 of");

  /* The keyboard: a click on the title moves the focus off the page controls, Space plays, and
     Space pauses. The chart then shows exactly the bars the server has revealed. */
  await page.locator("h1").click();
  await page.keyboard.press("Space");
  await expect(page.getByRole("button", { name: "Pause", exact: true })).toBeVisible();
  await expect.poll(async () => (await replayOf(request, id)).revealed, { timeout: 20_000 }).toBeGreaterThan(7);
  await page.keyboard.press("Space");
  await expect(page.getByRole("button", { name: "Play", exact: true })).toBeVisible();
  await expect
    .poll(async () => {
      const revealed = (await replayOf(request, id)).revealed;
      const shown = await chart.getAttribute("data-bars");
      return shown === String(revealed);
    })
    .toBe(true);

  /* A market buy at the cursor: it fills on the next bar the replay reveals. */
  await page.getByLabel("Quantity").fill("0.1");
  await page.getByRole("button", { name: "Place replay order", exact: true }).click();
  await expect(page.getByRole("status").filter({ hasText: "Order placed." })).toBeVisible();
  const before = await replayOf(request, id);
  expect(before.fills).toBe(0);

  await step.click();
  await expect.poll(async () => (await replayOf(request, id)).fills).toBe(1);
  await expect(page.getByTestId("replay-fills")).toHaveText("1");

  /* The fill rows on the page are the API's fills up to the cursor, and nothing later. */
  const fillsApi = await fillsOf(request, id);
  expect(fillsApi.fills.length).toBe(1);
  expect(fillsApi.fills.every((fill) => fill.time <= (fillsApi.time ?? 0))).toBe(true);
  const rows = page.getByTestId("replay-fill-row");
  await expect(rows).toHaveCount(fillsApi.fills.length);
  for (const [index, fill] of fillsApi.fills.entries()) {
    const cells = rows.nth(index).locator("td");
    await expect(cells.nth(1)).toHaveText(fill.side);
    await expect(cells.nth(2)).toHaveText(fill.quantity);
    await expect(cells.nth(3)).toHaveText(fill.price);
    await expect(cells.nth(4)).toHaveText(`${fill.fee} ${fill.fee_asset}`);
    await expect(cells.nth(5)).toHaveText(String(fill.order_id));
  }

  const api = await replayOf(request, id);
  await expect(page.getByTestId("replay-equity")).toHaveAttribute("data-value", api.equity ?? "");
  expect(api.equity).not.toBeNull();

  await page.getByRole("button", { name: "Stop and save as run", exact: true }).click();
  const link = page.getByRole("link", { name: "Open the run", exact: true });
  await expect(link).toBeVisible();
  const stopped = await replayOf(request, id);
  expect(stopped.status).toBe("stopped");
  expect(stopped.run_id).not.toBeNull();

  const run = await request.get(`/api/runs/${stopped.run_id}`);
  expect(run.ok(), await run.text()).toBe(true);
  expect(((await run.json()) as { kind: string }).kind).toBe("replay");
  await expect(link).toHaveAttribute("href", `/runs/${stopped.run_id}`);
});

test("the replay page shows Spanish labels only", async ({ page }) => {
  test.setTimeout(60_000);
  await page.goto("/");
  await page.evaluate(() => localStorage.setItem("pt.language", "es"));
  await page.goto("/replay");
  await expect(page.getByRole("button", { name: "Iniciar repetición", exact: true })).toBeVisible();
  await expect(page.getByLabel("Símbolo")).toBeVisible();
  await expect(page.getByText("Start replay")).toHaveCount(0);
  await expect(page.getByLabel("Symbol")).toHaveCount(0);
  await page.evaluate(() => localStorage.setItem("pt.language", "en"));
});

test("the replay pages pass axe in both themes", async ({ page, request }) => {
  test.setTimeout(240_000);
  const failures: string[] = [];
  for (const theme of ["light", "dark"]) {
    await page.goto("/");
    await page.evaluate((value) => localStorage.setItem("pt.theme", value), theme);
    await page.goto("/replay");
    const setup = await new AxeBuilder({ page }).analyze();
    for (const violation of setup.violations) failures.push(`${theme} setup ${violation.id}`);
  }
  await page.evaluate(() => localStorage.setItem("pt.theme", "light"));

  const id = await startAtThirdBar(page);
  for (const theme of ["light", "dark"]) {
    await page.goto("/");
    await page.evaluate((value) => localStorage.setItem("pt.theme", value), theme);
    await page.goto(`/replay?replay=${id}`);
    await expect(page.locator(".replay-chart")).toHaveAttribute("data-bars", "3");
    const result = await new AxeBuilder({ page }).analyze();
    for (const violation of result.violations) {
      failures.push(`${theme} session ${violation.id}: ${violation.nodes.map((n) => n.html.slice(0, 120)).join(" | ")}`);
    }
  }
  await page.evaluate(() => localStorage.setItem("pt.theme", "light"));

  await page.getByRole("button", { name: "Stop and save as run", exact: true }).click();
  await expect.poll(async () => (await replayOf(request, id)).status).toBe("stopped");
  expect(failures, "axe violations").toEqual([]);
});

test("a reload restores the cursor from ?replay=", async ({ page, request }) => {
  test.setTimeout(120_000);
  const id = await startAtThirdBar(page);
  const step = page.getByRole("button", { name: "Step", exact: true });
  await step.click();
  await step.click();
  await expect.poll(async () => (await replayOf(request, id)).revealed).toBe(5);

  await page.reload();
  await expect(page).toHaveURL(new RegExp(`[?&]replay=${id}`));
  await expect(page.locator(".replay-chart")).toHaveAttribute("data-bars", "5");
  await expect(page.getByTestId("replay-progress")).toContainText("Bar 5 of");

  await page.getByRole("button", { name: "Stop and save as run", exact: true }).click();
  await expect.poll(async () => (await replayOf(request, id)).status).toBe("stopped");
});
