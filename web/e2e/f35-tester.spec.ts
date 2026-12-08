import AxeBuilder from "@axe-core/playwright";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

/* F35 tester checks (AC1 to AC8) against the real backend, the offline market and the scripted
   model (web/e2e/support/fake-model.py). Only tests live here; no source file is changed. */

type Json = Record<string, any>; // eslint-disable-line @typescript-eslint/no-explicit-any

const DAY = 86_400_000;
const HOUR = 3_600_000;
const BT_START = 1_767_225_600_000; // the seeded candles start here (seed-candles.py)
const BT_END = BT_START + 2880 * HOUR;
const SECRET = "sk-test-SECRET-123";
const enRoot = JSON.parse(readFileSync(join(process.cwd(), "src/i18n/en.json"), "utf8")) as Json;
const en = enRoot.agents as Json;
const es = JSON.parse(readFileSync(join(process.cwd(), "src/i18n/es.json"), "utf8")).agents as Json;

const token = (): string => readFileSync(join(process.env.PT_E2E_DATA ?? "", "admin_token"), "utf8").trim();
const AUTH = () => ({ authorization: `Bearer ${token()}` });
const modelBase = (): string => `http://127.0.0.1:${process.env.PT_E2E_MODEL_PORT ?? ""}/v1`;

async function signIn(page: Page): Promise<void> {
  await page.goto(`/?token=${token()}`);
  await expect(page.getByText("Admin", { exact: true })).toBeVisible();
}

async function getJson(request: APIRequestContext, path: string): Promise<Json> {
  const res = await request.get(path, { headers: AUTH() });
  expect(res.status(), `GET ${path}`).toBe(200);
  return (await res.json()) as Json;
}

/* Sessions this file starts; each is stopped after its test so the max_agents cap (2) is not hit. */
const created: string[] = [];

async function startExternal(request: APIRequestContext, symbols: string[] = ["BTCUSDT"]): Promise<Json> {
  const res = await request.post("/api/agents", {
    headers: AUTH(),
    data: { kind: "trade", symbols, quote: "200", timeframe: "1h", driver: "external", silent_pause: true },
  });
  expect(res.status(), await res.text()).toBe(200);
  const agent = (await res.json()) as Json;
  created.push(agent.agent_id as string);
  return agent;
}

test.afterEach(async ({ request }) => {
  for (const id of created.splice(0)) {
    await request.post(`/api/agents/${encodeURIComponent(id)}/stop`, { headers: AUTH(), data: { close: false } });
  }
});

async function decide(request: APIRequestContext, id: string, body: Json): Promise<Json> {
  const res = await request.post(`/api/agents/${encodeURIComponent(id)}/decisions`, { headers: AUTH(), data: body });
  expect(res.status(), await res.text()).toBe(200);
  return (await res.json()) as Json;
}

/* The value of one labelled fact in the first definition list of the page. */
function fact(page: Page, label: string) {
  return page
    .locator("dl.facts")
    .first()
    .locator("dt", { hasText: label })
    .locator("xpath=following-sibling::dd[1]");
}

async function saveStrategy(request: APIRequestContext, name: string, code: string): Promise<number> {
  const res = await request.post("/api/strategies", { headers: AUTH(), data: { name, code, note: "f35 tester" } });
  expect(res.status(), await res.text()).toBe(200);
  return ((await res.json()) as Json).version as number;
}

async function exampleCode(request: APIRequestContext): Promise<string> {
  const guide = (await (await request.get("/api/guide")).json()) as { examples?: Record<string, string> };
  return Object.values(guide.examples ?? {})[0] ?? "";
}

/* Flattened English strings of the agents namespace that Spanish must not show. */
function englishLeftovers(): string[] {
  const out: string[] = [];
  const walk = (a: unknown, b: unknown) => {
    if (typeof a === "string" && typeof b === "string") {
      if (a !== b && a.length >= 4 && !a.includes("{{")) out.push(a);
    } else if (a && b && typeof a === "object" && typeof b === "object") {
      for (const k of Object.keys(a)) walk((a as Json)[k], (b as Json)[k]);
    }
  };
  walk(en, es);
  return out;
}

test.describe("F35 tester", () => {
  test.setTimeout(240_000);

  test("AC1a trade form: an API field error shows at its field with the hint", async ({ page }) => {
    await signIn(page);
    await page.goto("/agents");
    await page.getByRole("button", { name: "Start session" }).first().click();
    await page.getByLabel(/^Symbols/).fill("NOTREAL1");
    await page.getByLabel(/^Budget/).fill("999999999");
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith("/api/agents") && r.request().method() === "POST"),
      page.getByRole("button", { name: "Start session" }).last().click(),
    ]);
    const body = (await res.json()) as Json;
    const location = (body.error?.details?.location ?? "") as string;
    console.log(`AC1a API ${res.status()} code=${body.error?.code} location=${location} hint=${body.error?.hint}`);
    expect(res.status()).toBeGreaterThanOrEqual(400);
    expect(location, "the API names a field").not.toBe("");
    /* The form's field is "symbols"; a backend location "symbol" has no matching field. */
    const field = location === "symbol" ? "symbols" : location;
    const expectedHint = en.form.hint[field] as string | undefined;
    expect(expectedHint, `a UI hint for ${field}`).toBeTruthy();
    const shown = page.locator("label.field", { has: page.locator(".field-error") });
    await expect(shown, `the field error sits at ${field}`).toHaveCount(1);
    await expect(shown.locator(".field-error")).toHaveText(expectedHint ?? "");
  });

  test("AC1b strategy versions: only qualified versions are offered, the reason is shown, and the backend agrees", async ({
    page,
    request,
  }) => {
    test.setTimeout(240_000);
    const name = `f35t-${Date.now().toString(36)}`;
    const code = await exampleCode(request);
    expect(code.length, "the guide has an example").toBeGreaterThan(0);
    expect(await saveStrategy(request, name, code)).toBe(1);
    const run = await request.post("/api/runs?wait=60", {
      headers: AUTH(),
      data: { symbol: "BTCUSDT", timeframe: "1h", start: BT_START, end: BT_END, strategy: name },
    });
    expect(run.status(), await run.text()).toBeLessThan(300);
    expect(((await run.json()) as Json).status, "the v1 backtest finished").toBe("done");
    expect(await saveStrategy(request, name, `${code}\n# f35 tester version two\n`)).toBe(2);

    await signIn(page);
    await page.goto("/agents");
    await page.getByRole("button", { name: "Start session" }).first().click();
    await page.getByRole("radio", { name: "Supervisor" }).check();
    const group = page.getByRole("group", { name });
    const v1 = group.getByRole("checkbox", { name: "v1" });
    const v2 = group.getByRole("checkbox", { name: "v2" });
    await expect(v2).toBeDisabled();
    await expect(page.locator(`[id="why-${name}@2"]`)).toHaveText(en.form.notQualified.no_backtest);
    const v1Offered = await v1.isEnabled();
    console.log(`AC1b v1 offered=${v1Offered}, v2 offered=${await v2.isEnabled()}`);
    console.log(`AC1b v1 reason: ${await page.locator(`[id="why-${name}@1"]`).innerText()}`);
    const webUrl = `/api/runs?strategy=${name}&status=done&sort=created&descending=true&limit=200&offset=0`;
    const webRes = await request.get(webUrl, { headers: AUTH() });
    console.log(`AC1b web runs query ${webRes.status()}: ${(await webRes.text()).slice(0, 300)}`);

    const refused = await request.post("/api/agents", {
      headers: AUTH(),
      data: {
        kind: "supervise",
        symbols: ["BTCUSDT"],
        quote: "200",
        timeframe: "1h",
        driver: "external",
        silent_pause: true,
        strategies: [{ strategy: name, version: 2, ranges: {} }],
      },
    });
    console.log(`AC1b backend start with v2 (not offered): ${refused.status()} ${(await refused.json()).error?.code}`);
    expect(refused.status(), "the backend refuses the version the web does not offer").toBeGreaterThanOrEqual(400);

    if (!v1Offered) {
      test.info().annotations.push({ type: "note", description: "v1 not offered: its reason is in the UI" });
      return;
    }
    await v1.check();
    await page.getByLabel(/^Symbols/).fill("BTCUSDT");
    const [res] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith("/api/agents") && r.request().method() === "POST"),
      page.getByRole("button", { name: "Start session" }).last().click(),
    ]);
    console.log(`AC1b web start with v1 (offered): ${res.status()}`);
    expect(res.status(), "the backend accepts the version the web offers").toBe(200);
    await expect(page).toHaveURL(/\/agents\/[^/]+$/);
    const started = (await res.json()) as Json;
    await request.post(`/api/agents/${encodeURIComponent(started.agent_id)}/stop`, { headers: AUTH(), data: { close: false } });
  });

  test("AC2 session numbers equal GET /api/agents/{id}; markers and the timeline are linked", async ({ page, request }) => {
    const agent = await startExternal(request);
    const id = agent.agent_id as string;
    await decide(request, id, { action: "hold", reasoning: "F35 tester hold one", confidence: "0.5" });
    await decide(request, id, { action: "buy", reasoning: "F35 tester buy two", confidence: "0.7" });
    const view = await getJson(request, `/api/agents/${encodeURIComponent(id)}`);
    const journal = (await getJson(request, `/api/agents/${encodeURIComponent(id)}/journal`)) as unknown as Json[];

    await signIn(page);
    await page.goto(`/agents/${encodeURIComponent(id)}`);
    await expect(page.getByTestId("agent-status")).toHaveText("Running");
    const mismatches: string[] = [];
    const check = (label: string, shown: string, api: string) => {
      if (shown !== api) mismatches.push(`${label}: shown "${shown}" api "${api}"`);
    };
    check("budget", (await fact(page, en.detail.budget).innerText()).trim(), `${view.budget} ${view.quote_asset}`);
    check("equity", (await fact(page, en.detail.equity).innerText()).trim(), view.equity ?? en.missing);
    check("pnl", (await fact(page, en.detail.pnl).innerText()).trim(), view.pnl ?? en.missing);

    const headroom = page.locator("section[aria-labelledby='headroom-title'] tbody tr");
    const rowOf = async (key: string) => {
      const label = en.limit[key] as string;
      const row = headroom.filter({ has: page.getByRole("rowheader", { name: label, exact: true }) });
      return (await row.locator("td").allInnerTexts()).map((s) => s.trim());
    };
    const orders = await rowOf("orders_per_hour");
    check("orders left", orders[1] ?? "", String(view.orders_left));
    const position = await rowOf("max_position_pct");
    check("position used", position[0] ?? "", `${view.position_used_pct}%`);
    const loss = await rowOf("daily_loss_pct");
    check("loss left", loss[1] ?? "", view.loss_left ?? en.missing);

    await expect(page.locator(".chart")).toHaveAttribute("data-decision-markers", String(journal.length), { timeout: 10_000 });
    expect(mismatches, "numbers that differ from the API").toEqual([]);

    const entries = page.locator("li.decision");
    await expect(entries).toHaveCount(journal.length);
    const second = entries.nth(1);
    await second.locator("button.decision-head").click();
    await expect(second).toHaveClass(/selected/);
    await expect(second.locator("button.decision-head")).toHaveAttribute("aria-pressed", "true");
    await expect(entries.nth(0)).not.toHaveClass(/selected/);
    console.log("AC2 timeline click highlights its marker (chart size 2 via selectedDecision); chart-to-timeline click not verifiable from DOM");
  });

  test("AC2 briefing dialog shows the stored briefing_text (built-in session)", async ({ page, request }) => {
    test.setTimeout(240_000);
    const model = await request.put("/api/settings/model", {
      headers: AUTH(),
      data: { provider: "openai_compatible", base_url: modelBase(), model: "scripted", builtin_enabled: true, api_key: "tester-key-f35" },
    });
    expect(model.status()).toBe(200);
    const res = await request.post("/api/agents", {
      headers: AUTH(),
      data: { kind: "trade", symbols: ["BTCUSDT"], quote: "200", timeframe: "1m", driver: "builtin", silent_pause: true },
    });
    expect(res.status(), await res.text()).toBe(200);
    const id = ((await res.json()) as Json).agent_id as string;
    let stored = "";
    await expect
      .poll(
        async () => {
          const rows = (await (await request.get(`/api/agents/${encodeURIComponent(id)}/journal`, { headers: AUTH() })).json()) as Json[];
          stored = (rows.find((r) => typeof r.briefing_text === "string")?.briefing_text as string | undefined) ?? "";
          return stored.length;
        },
        { timeout: 200_000, intervals: [2_000] },
      )
      .toBeGreaterThan(0);
    await signIn(page);
    await page.goto(`/agents/${encodeURIComponent(id)}`);
    await page.getByRole("button", { name: en.timeline.briefing }).first().click();
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    const shown = await dialog.locator("pre").evaluate((node) => node.textContent ?? "");
    expect(shown).toBe(stored);
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await request.post(`/api/agents/${encodeURIComponent(id)}/stop`, { headers: AUTH(), data: { close: false } });
  });

  test("API log_decision returns the decision_id it stores", async ({ request }) => {
    const agent = await startExternal(request);
    const id = agent.agent_id as string;
    const posted = await decide(request, id, { action: "hold", reasoning: "id check", confidence: "0.5" });
    const stored = (await getJson(request, `/api/agents/${encodeURIComponent(id)}/journal`)) as unknown as Json[];
    expect(posted.decision_id, "the POST response id equals the journal id").toBe(stored[0]?.decision_id);
  });

  test("AC5 report tab equals GET /report; compare table equals GET /api/compare/modes", async ({ page, request }) => {
    const agent = await startExternal(request);
    const id = agent.agent_id as string;
    await decide(request, id, { action: "hold", reasoning: "F35 report hold", confidence: "0.6" });
    const report = await getJson(request, `/api/agents/${encodeURIComponent(id)}/report`);
    await signIn(page);
    await page.goto(`/agents/${encodeURIComponent(id)}`);
    const card = (heading: string, label: string) =>
      page.locator(`section[aria-labelledby='${heading}'] dt`, { hasText: label }).locator("xpath=following-sibling::dd[1]");
    const mismatches: string[] = [];
    const check = (label: string, shown: string, api: string) => {
      if (shown !== api) mismatches.push(`${label}: shown "${shown}" api "${api}"`);
    };
    check("decisions", (await card("hits-title", en.report.decisions).innerText()).trim(), String(report.decisions.count));
    check("pending", (await card("hits-title", en.report.pending).innerText()).trim(), String(report.decisions.pending));
    const rate = report.decisions.hit_rate_4h as { hits: number; count: number; pct: number | null };
    const rateText = rate.count === 0 ? en.missing : `${rate.hits}/${rate.count}${rate.pct === null ? "" : ` (${rate.pct}%)`}`;
    check("hit 4 h", (await card("hits-title", en.report.hit4h).innerText()).trim(), rateText);
    const forward = report.forward.return_pct as number | null;
    const shownReturn = (await card("forward-title", en.report.metric.return_pct).innerText()).trim();
    if (forward !== null && Math.abs(Number(shownReturn.replace(/,/g, "")) - forward) > 0.005) {
      mismatches.push(`return: shown "${shownReturn}" api ${forward}`);
    }
    const warnings = await page.locator("section[aria-labelledby='warn-title'] li").allInnerTexts();
    const apiWarnings = report.warnings as string[];
    if (apiWarnings.length === 0) check("warnings", (await page.getByText(en.report.noWarnings).innerText()).trim(), en.report.noWarnings);
    else check("warnings", warnings.map((w) => w.trim()).join("|"), apiWarnings.join("|"));
    expect(mismatches, "report numbers that differ from the API").toEqual([]);

    await page.goto("/agents/compare");
    const today = Date.now();
    const from = new Date(today - 30 * DAY).toISOString().slice(0, 10);
    const to = new Date(today).toISOString().slice(0, 10);
    const start = Date.parse(`${from}T00:00:00Z`);
    const end = Date.parse(`${to}T00:00:00Z`) + DAY;
    const api = await getJson(request, `/api/compare/modes?symbol=BTCUSDT&start=${start}&end=${end}&include_backtests=false`);
    await page.getByRole("button", { name: en.compare.submit }).click();
    const table = page.getByRole("table", { name: en.compare.table });
    await expect(table).toBeVisible();
    const compareMismatch: string[] = [];
    const rows = (api.rows as Json[]) ?? [];
    for (const row of rows) {
      const byId = row.kind === "trade" || row.kind === "supervise";
      const tr = byId
        ? table.locator("tbody tr", { has: page.locator(`a[href="/agents/${encodeURIComponent(row.id as string)}"]`) })
        : table.locator("tbody tr", { hasText: row.label as string });
      if ((await tr.count()) === 0) {
        compareMismatch.push(`row missing: ${row.label}`);
        continue;
      }
      const text = (await tr.first().innerText()).replace(/\s+/g, " ");
      const decisions = row.decisions === null ? en.missing : String(row.decisions);
      if (!text.includes(decisions)) compareMismatch.push(`${row.label}: decisions ${decisions} not in "${text}"`);
      if (row.hit_rate_4h_pct !== null && !text.includes(`${row.hit_rate_4h_pct}%`)) {
        compareMismatch.push(`${row.label}: hit ${row.hit_rate_4h_pct}% not in "${text}"`);
      }
    }
    console.log(`AC5 compare rows api=${rows.length}`);
    expect(compareMismatch, "compare cells that differ from the API").toEqual([]);
  });

  test("AC7 untrusted reasoning is inert, clamped, and expands with show more", async ({ page, request }) => {
    const agent = await startExternal(request);
    const id = agent.agent_id as string;
    /* The backend refuses reasoning over 600 characters (check_decision), so the 5,000-char line
       cannot reach the journal through log_decision; a 590-char line still exercises the clamp. */
    const tooLong = await request.post(`/api/agents/${encodeURIComponent(id)}/decisions`, {
      headers: AUTH(),
      data: { action: "hold", reasoning: "A".repeat(5000), confidence: "0.4" },
    });
    console.log(`AC7 5,000-char reasoning via log_decision: ${tooLong.status()} ${((await tooLong.json()) as Json).error?.code}`);
    const reasoning = `<img src=x onerror=window.__pwned=1> **bold** [x](javascript:alert(1)) ${"A".repeat(500)}`;
    const logged = await decide(request, id, { action: "hold", reasoning, confidence: "0.4" });
    expect((logged.reasoning as string).length, "the backend keeps the line").toBeGreaterThan(500);
    await signIn(page);
    await page.goto(`/agents/${encodeURIComponent(id)}`);
    /* The row is located by its stored id from the journal (the POST response id is checked in its
       own test, "log_decision returns the stored id"). */
    const stored = (await getJson(request, `/api/agents/${encodeURIComponent(id)}/journal`)) as unknown as Json[];
    const row = stored.find((r) => String(r.reasoning).startsWith("<img"));
    expect(row, "the logged decision is in the journal").toBeDefined();
    const entry = page.locator(`#decision-${row?.decision_id as number}`);
    await expect(entry).toBeVisible();
    expect(await page.evaluate(() => (window as unknown as { __pwned?: unknown }).__pwned)).toBeUndefined();
    await expect(page.locator(".timeline img, .timeline-list img")).toHaveCount(0);
    await expect(entry.locator("p.agent-text")).toContainText("<img src=x onerror=window.__pwned=1> **bold**");
    await expect(entry.locator("p.agent-text strong")).toHaveCount(0);
    const clamped = await entry.locator("p.agent-text").innerText();
    expect(clamped.length, "clamped to about 400 characters").toBeLessThan(420);
    await entry.getByRole("button", { name: en.showMore }).click();
    const full = await entry.locator("p.agent-text").innerText();
    expect(full.length).toBeGreaterThanOrEqual(reasoning.length - 2);
    await expect(entry.getByRole("button", { name: en.showLess })).toBeVisible();
    expect(await page.evaluate(() => (window as unknown as { __pwned?: unknown }).__pwned)).toBeUndefined();
  });

  test("AC6 saving the key keeps it out of the DOM, responses and storage; non-admin is read-only", async ({ page, request }) => {
    const bodies: string[] = [];
    page.on("response", async (res) => {
      if (!res.url().includes("/api/") || /stream|\/events/.test(res.url())) return;
      try {
        bodies.push(await res.text());
      } catch {
        /* no body */
      }
    });
    await request.put("/api/settings/model", {
      headers: AUTH(),
      data: { provider: "openai_compatible", base_url: modelBase(), model: "scripted", builtin_enabled: true },
    });
    await signIn(page);
    await page.goto("/settings");
    const keyInput = page.getByLabel(/^API key/);
    await keyInput.fill(SECRET);
    await page.getByRole("button", { name: en.model.save }).click();
    await expect(page.getByText(en.model.keySet)).toBeVisible();
    await page.getByRole("button", { name: en.model.test }).click();
    await expect(page.getByRole("status").filter({ hasText: "Tool calling: Yes" })).toBeVisible();
    await expect(page.getByText(en.model.keySet)).toBeVisible();
    expect(await page.locator("body").innerHTML()).not.toContain(SECRET);
    expect(await keyInput.inputValue()).toBe("");
    const storage = await page.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }));
    expect(storage).not.toContain(SECRET);
    expect(bodies.filter((b) => b.includes(SECRET)), "responses carrying the key").toEqual([]);

    await page.context().clearCookies();
    await page.goto("/settings");
    await expect(page.getByText(en.model.readOnly)).toBeVisible();
    await expect(page.getByLabel(/^API key/)).toBeDisabled();
    await expect(page.getByRole("button", { name: en.model.save })).toBeDisabled();
    const noAdmin = await request.put("/api/settings/model", { data: { provider: "ollama", base_url: "http://x", model: "m", context: 1, temperature: 0, timeout_s: 1, max_concurrent: 1, calls_per_day: 1, tokens_per_day: 1, builtin_enabled: false } });
    expect([401, 403], "model save without the admin token is refused").toContain(noAdmin.status());
  });

  test("AC4 Loosen is admin only and journaled; non-admin has no controls that change anything", async ({ page, request }) => {
    const agent = await startExternal(request);
    const id = agent.agent_id as string;
    await signIn(page);
    await page.goto(`/agents/${encodeURIComponent(id)}`);
    const before = (await getJson(request, `/api/agents/${encodeURIComponent(id)}`)).limits.orders_per_hour as string;
    await page.getByRole("button", { name: en.headroom.loosenLabel.replace("{{limit}}", en.limit.orders_per_hour) }).click();
    const dialog = page.getByRole("dialog");
    const next = String(Number(before) + 10);
    await dialog.getByLabel(en.headroom.newValue).fill(next);
    await dialog.getByRole("button", { name: en.headroom.confirm }).click();
    await expect.poll(async () => (await getJson(request, `/api/agents/${encodeURIComponent(id)}`)).limits.orders_per_hour).toBe(next);
    const events = (await (await request.get(`/api/agents/${encodeURIComponent(id)}/events`, { headers: AUTH() })).json()) as Json[];
    const journaled = events.some((e) => /orders_per_hour|limit/i.test(`${e.kind} ${e.detail}`));
    console.log(`AC4 loosen ${before} -> ${next}; journal events=${events.length}, journaled=${journaled}`);
    expect(journaled, "the loosen is in the session's events").toBe(true);

    await page.context().clearCookies();
    await page.goto(`/agents/${encodeURIComponent(id)}`);
    await expect(page.getByTestId("agent-status")).toBeVisible();
    await expect(page.getByRole("button", { name: /^Loosen/ })).toHaveCount(0);
    await page.goto("/agents");
    await expect(page.getByRole("button", { name: en.list.pauseAll })).toBeDisabled();
    const pauseNoAdmin = await request.post("/api/agents/pause-all");
    expect([401, 403], "pause-all without the admin token is refused").toContain(pauseNoAdmin.status());
    const loosenNoAdmin = await request.put(`/api/agents/${encodeURIComponent(id)}/limits`, { data: { limits: { orders_per_hour: "999" } } });
    expect([401, 403], "loosen without the admin token is refused").toContain(loosenNoAdmin.status());
  });

  test("AC8 keyboard: tab to the start form, submit with Enter, open and close the briefing with the keyboard", async ({ page, request }) => {
    const agent = await startExternal(request);
    await signIn(page);
    await page.goto("/agents");
    const toggle = page.getByRole("button", { name: "Start session" }).first();
    await toggle.focus();
    await page.keyboard.press("Enter");
    const form = page.getByRole("form", { name: en.form.title });
    await expect(form).toBeVisible();
    let inForm = false;
    for (let i = 0; i < 10 && !inForm; i++) {
      await page.keyboard.press("Tab");
      inForm = await page.evaluate(() => {
        const active = document.activeElement;
        return active !== null && active.closest("form.agent-form") !== null;
      });
    }
    expect(inForm, "Tab reaches the start form").toBe(true);
    await page.getByLabel(/^Symbols/).fill("NOTREAL1");
    await page.getByRole("button", { name: "Start session" }).last().focus();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("alert").first()).toBeVisible();

    await page.goto(`/agents/${encodeURIComponent(agent.agent_id as string)}`);
    await decide(request, agent.agent_id as string, { action: "hold", reasoning: "keyboard dialog", confidence: "0.2" });
    await page.reload();
    const briefing = page.getByRole("button", { name: en.timeline.briefing }).first();
    await briefing.focus();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog");
    await expect(dialog).toBeVisible();
    expect(await page.evaluate(() => document.activeElement?.textContent ?? "")).toContain(enRoot.common.close);
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    expect(await page.evaluate(() => document.activeElement?.textContent ?? "")).toContain(en.timeline.briefing);
  });

  test("AC8 axe finds 0 violations on the agent pages and the Model section in both themes", async ({ page, request }) => {
    const agent = await startExternal(request);
    const paths = ["/agents", `/agents/${encodeURIComponent(agent.agent_id as string)}`, "/agents/compare", "/settings"];
    await signIn(page);
    const failures: string[] = [];
    for (const theme of ["light", "dark"]) {
      await page.goto("/");
      await page.evaluate((value) => localStorage.setItem("pt.theme", value), theme);
      for (const path of paths) {
        await page.goto(path);
        await expect(page.locator("main")).toBeVisible();
        const result = await new AxeBuilder({ page }).analyze();
        for (const v of result.violations) {
          failures.push(`${path} ${theme} ${v.id}: ${v.nodes.map((n) => n.html.slice(0, 160)).join(" | ")}`);
        }
      }
    }
    console.log(failures.join("\n"));
    expect(failures, "axe violations").toEqual([]);
    await page.evaluate(() => localStorage.setItem("pt.theme", "light"));
  });

  test("AC8 Spanish agent pages and the Model section show no English labels", async ({ page }) => {
    await signIn(page);
    await page.goto("/settings");
    await page.getByRole("radio", { name: "Español" }).check();
    const pairs = englishLeftovers();
    const leftovers: string[] = [];
    for (const path of ["/agents", "/agents/compare", "/settings"]) {
      await page.goto(path);
      await expect(page.locator("main")).toBeVisible();
      const lines = (await page.locator("body").innerText()).split("\n").map((l) => l.trim());
      for (const line of lines) if (pairs.includes(line)) leftovers.push(`${path}: "${line}"`);
    }
    const same = Object.entries(flatten(en)).filter(([key, value]) => flatten(es)[key] === value && value.length >= 4).map(([key]) => key);
    console.log(`AC8 es strings identical to en: ${same.join(", ")}`);
    await page.goto("/settings");
    await page.getByRole("radio", { name: "English" }).check();
    expect(leftovers).toEqual([]);
  });

  test("AC4 pause all pauses every running session and reports the count", async ({ page, request }) => {
    const all = (await (await request.get("/api/agents", { headers: AUTH() })).json()) as Json[];
    const running = all.filter((row) => row.status === "running").length;
    await signIn(page);
    await page.goto("/agents");
    await page.getByRole("button", { name: en.list.pauseAll }).click();
    await page.getByRole("button", { name: en.list.pauseAllConfirm, exact: true }).click();
    await expect(page.getByRole("status").filter({ hasText: /Paused \d+ agent sessions/ })).toHaveText(
      en.list.pausedCount.replace("{{count}}", String(running)),
    );
    const after = (await (await request.get("/api/agents", { headers: AUTH() })).json()) as Json[];
    expect(after.filter((row) => row.status === "running")).toEqual([]);
  });
});

function flatten(node: Json, prefix = ""): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [key, value] of Object.entries(node)) {
    const path = prefix ? `${prefix}.${key}` : key;
    if (typeof value === "string") out[path] = value;
    else if (value && typeof value === "object") Object.assign(out, flatten(value as Json, path));
  }
  return out;
}
