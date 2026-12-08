import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

/* F35 supervisor start, end to end: a clean version (no guard warnings) is offered and starts.
   A run has warnings while the holdout is off (the holdout-off notice) and while it is unchecked,
   so the clean run is made the way the guard intends: holdout on, the request checked on the
   holdout (POST /api/runs/{id}/holdout), then the same request again. The holdout is set back to 0
   afterwards. Market: the seeded BTCUSDT 1h candles (2880 bars). */

const HOUR = 3_600_000;
const BT_START = 1_767_225_600_000; // seed-candles.py START
const BT_END = BT_START + 2880 * HOUR;
const STRATEGY = "f35clean";
const CODE = `from pt_sdk import Context, Strategy


class FastSlow(Strategy):
    params = {"fast": 5, "slow": 20, "risk_pct": 95.0}
    warmup = 20

    def on_candle(self, ctx: Context) -> None:
        fast = ctx.close[-self.p.fast :].mean()
        slow = ctx.close[-self.p.slow :].mean()
        if fast > slow and ctx.position == 0:
            ctx.buy(percent=self.p.risk_pct)
        elif fast < slow and ctx.position > 0:
            ctx.sell(percent=100)
`;

type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

const token = (): string => readFileSync(join(process.env.PT_E2E_DATA ?? "", "admin_token"), "utf8").trim();
const AUTH = () => ({ authorization: `Bearer ${token()}` });
const created: string[] = [];

async function signIn(page: Page): Promise<void> {
  await page.goto(`/?token=${token()}`);
  await expect(page.getByText("Admin", { exact: true })).toBeVisible();
}

async function setHoldout(request: APIRequestContext, pct: number): Promise<void> {
  const res = await request.put("/api/settings/holdout", { headers: AUTH(), data: { holdout_pct: pct } });
  expect(res.status(), await res.text()).toBe(200);
}

test.afterEach(async ({ request }) => {
  for (const id of created.splice(0)) {
    await request.post(`/api/agents/${encodeURIComponent(id)}/stop`, { headers: AUTH(), data: { close: false } });
  }
});

test("a clean version is offered to a supervisor, starts, and shows as allowed", async ({ page, request }) => {
  test.setTimeout(240_000);
  let holdoutOn = false;
  try {
    const saved = await request.post("/api/strategies", { headers: AUTH(), data: { name: STRATEGY, code: CODE, note: "f35 supervisor start" } });
    expect(saved.status(), await saved.text()).toBe(200);
    expect(((await saved.json()) as Json).version).toBe(1);

    await setHoldout(request, 20);
    holdoutOn = true;
    /* A new attempts epoch: the deflated Sharpe counts only this test's attempts on the data (the
       other specs share the backend and its earlier attempts would flag this clean run). */
    const reset = await request.post("/api/settings/attempts/reset", { headers: AUTH() });
    expect(reset.status(), await reset.text()).toBe(200);
    const request1 = { symbol: "BTCUSDT", timeframe: "1h", start: BT_START, end: BT_END, strategy: STRATEGY };
    const first = await request.post("/api/runs?wait=120", { headers: AUTH(), data: request1 });
    const firstRun = (await first.json()) as Json;
    expect(firstRun.status, "the first backtest finished").toBe("done");
    expect(firstRun.warnings, "not yet checked on the holdout").not.toEqual([]);

    const checked = await request.post(`/api/runs/${encodeURIComponent(firstRun.run_id as string)}/holdout`, { headers: AUTH() });
    expect(checked.status(), await checked.text()).toBe(200);

    const clean = (await (await request.post("/api/runs?wait=120", { headers: AUTH(), data: request1 })).json()) as Json;
    expect(clean.status).toBe("done");
    expect(clean.warnings, "the clean run has no guard warnings").toEqual([]);
    console.log(`F35 supervisor start: run ${clean.run_id} clean (warnings []) on ${STRATEGY}@1, 1h, ${BT_START}..${BT_END}`);

    await signIn(page);
    await page.goto("/agents");
    await page.getByRole("button", { name: "Start session" }).first().click();
    await page.getByRole("radio", { name: "Supervisor" }).check();
    const group = page.getByRole("group", { name: STRATEGY });
    const v1 = group.getByRole("checkbox", { name: /^v1/ });
    await expect(v1).toBeEnabled();
    await v1.check();
    await page.getByLabel(/^Symbols/).fill("BTCUSDT");
    await page.getByLabel(/^Wake timeframe/).selectOption("1h");
    await page.getByLabel(/^Driver/).selectOption("external");

    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith("/api/agents") && r.request().method() === "POST"),
      page.getByRole("button", { name: "Start session" }).last().click(),
    ]);
    expect(res.status(), await res.text()).toBe(200);
    const started = (await res.json()) as Json;
    created.push(started.agent_id as string);

    await expect(page).toHaveURL(new RegExp(`/agents/${encodeURIComponent(started.agent_id as string)}$`));
    const view = (await (await request.get(`/api/agents/${encodeURIComponent(started.agent_id as string)}`, { headers: AUTH() })).json()) as Json;
    expect(view.kind).toBe("supervise");
    expect(view.allowed.map((a: Json) => a.strategy)).toEqual([`${STRATEGY}@1`]);
    await expect(page.getByText(`${STRATEGY}@1`).first()).toBeVisible();
  } finally {
    if (holdoutOn) await setHoldout(request, 0);
  }
});
