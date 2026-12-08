/* F35: a built-in agent session runs against the scripted model (no real model): the first wake
   holds, the second places a small buy. The person sees the decisions on the chart and in the
   journal, the order, the controls, and the model connection with its key kept out of the page. */
import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const adminToken = (): string => readFileSync(join(process.env.PT_E2E_DATA ?? "", "admin_token"), "utf8").trim();
const modelBase = (): string => `http://127.0.0.1:${process.env.PT_E2E_MODEL_PORT ?? ""}/v1`;
const SECRET = "e2e-secret-key-f35";

async function signIn(page: Page): Promise<void> {
  await page.goto(`/?token=${adminToken()}`);
  await expect(page.getByText("Admin", { exact: true })).toBeVisible();
}

test("a built-in session decides twice, places an order, and can be paused and stopped", async ({ page }) => {
  test.setTimeout(330_000);
  await signIn(page);

  const model = await page.request.put("/api/settings/model", {
    data: {
      provider: "openai_compatible",
      base_url: modelBase(),
      model: "scripted",
      builtin_enabled: true,
      api_key: SECRET,
    },
  });
  expect(model.status()).toBe(200);
  expect((await model.json()).api_key).toBe("set");

  await page.goto("/settings");
  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByText("Tool calling: Yes")).toBeVisible();
  await expect(page.getByText("Key: set")).toBeVisible();
  await expect(page.locator("body")).not.toContainText(SECRET);

  await page.goto("/agents");
  await expect(page.getByRole("heading", { level: 1, name: "Agents" })).toBeVisible();
  await page.getByRole("button", { name: "Start session" }).click();
  await page.getByLabel(/^Wake timeframe/).selectOption("1m");
  await page.getByLabel(/^Driver/).selectOption("builtin");
  await page.getByRole("button", { name: "Start session" }).last().click();
  await expect(page).toHaveURL(/\/agents\/[^/]+$/);
  const agentId = decodeURIComponent(new URL(page.url()).pathname.split("/").pop() ?? "");

  const chart = page.locator(".chart");
  // The first wake (the next minute close) holds; its reasoning is plain text.
  const hold = page.getByRole("button", { name: /Hold/ }).first();
  await expect(hold).toBeVisible({ timeout: 120_000 });
  await expect(chart).toHaveAttribute("data-decision-markers", "1", { timeout: 3_000 });
  await expect(page.locator("img[src='x']")).toHaveCount(0);
  await expect(page.getByText("<img src=x onerror=alert(1)>", { exact: false }).first()).toBeVisible();

  // The second wake places a small market buy and decides buy.
  const buy = page.getByRole("button", { name: /Buy/ }).first();
  await expect(buy).toBeVisible({ timeout: 150_000 });
  // A fill wakes the session again, so there may be a third decision by now.
  await expect
    .poll(async () => Number(await chart.getAttribute("data-decision-markers")), { timeout: 3_000 })
    .toBeGreaterThanOrEqual(2);
  const api = await page.request.get(`/api/agents/${encodeURIComponent(agentId)}/journal`);
  const journal = (await api.json()) as { action: string; orders_placed: number[] }[];
  expect(journal.map((row) => row.action)).toEqual(expect.arrayContaining(["buy", "hold"]));
  expect(journal.some((row) => row.orders_placed.length > 0)).toBe(true);

  const view = await (await page.request.get(`/api/agents/${encodeURIComponent(agentId)}`)).json();
  await expect(page.getByTestId("agent-status")).toHaveText("Running");
  expect(view.budget).toBe("200");
  await expect(page.getByText(`${view.budget} ${view.quote_asset}`).first()).toBeVisible();

  await page.getByRole("button", { name: "Pause" }).click();
  await expect(page.getByTestId("agent-status")).toHaveText(/Paused/);
  await page.getByRole("button", { name: "Resume" }).click();
  await expect(page.getByTestId("agent-status")).toHaveText("Running");

  await page.getByRole("button", { name: "Stop session", exact: true }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Confirm stop" }).click();
  await expect(page.getByTestId("agent-status")).toHaveText("Stopped");

  await page.goto("/settings");
  await expect(page.locator("body")).not.toContainText(SECRET);
  const stored = await page.evaluate(() => JSON.stringify({ ...localStorage }));
  expect(stored).not.toContain(SECRET);
});
