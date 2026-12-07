import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";
import { spawn, type ChildProcess } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

import { formatNumber } from "../src/format/format";

/* F18 tester checks against the build served by the real backend. The shared server comes from
   playwright.config.ts (stopped by Playwright). The restart check starts its own backend on a
   second port and data dir and stops every process it starts in a finally block. */

const repo = resolve(process.cwd(), "..");
const PY = join(repo, ".venv", "Scripts", "python.exe");
const ROUTES = [
  "markets",
  "spot",
  "wallet",
  "orders",
  "alerts",
  "strategies",
  "runs",
  "compare",
  "live",
  "data",
  "settings",
] as const;
const TOKENS = [
  "--bg",
  "--panel",
  "--raise",
  "--line",
  "--text",
  "--dim",
  "--up",
  "--down",
  "--accent",
  "--accent-text",
  "--focus",
] as const;

const readJson = (name: "en" | "es"): Record<string, unknown> =>
  JSON.parse(
    readFileSync(join(repo, "web", "src", "i18n", `${name}.json`), "utf8"),
  ) as Record<string, unknown>;

const enNav = (readJson("en").nav ?? {}) as Record<string, string>;
const titleOf = (id: string): string => enNav[id] ?? "";

const adminToken = (dir = process.env.PT_E2E_DATA ?? ""): string =>
  readFileSync(join(dir, "admin_token"), "utf8").trim();

const leaves = (value: unknown, out: string[] = []): string[] => {
  if (typeof value === "string") {
    out.push(value);
  } else if (value && typeof value === "object") {
    for (const child of Object.values(value)) {
      leaves(child, out);
    }
  }
  return out;
};

const wordsOf = (text: string): string[] => text.toLowerCase().match(/\p{L}+/gu) ?? [];

async function startBackend(port: number, dataDir: string): Promise<ChildProcess> {
  const child = spawn(PY, ["-m", "papertrading"], {
    cwd: repo,
    env: {
      ...process.env,
      PT_HOST: "127.0.0.1",
      PT_PORT: String(port),
      PT_DATA_DIR: dataDir,
    },
    stdio: "ignore",
    windowsHide: true,
  });
  const deadline = Date.now() + 60_000;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) {
      throw new Error(`backend exited with ${child.exitCode}`);
    }
    try {
      const response = await fetch(`http://127.0.0.1:${port}/health`);
      if (response.ok) {
        return child;
      }
    } catch {
      /* not up yet */
    }
    await new Promise((done) => setTimeout(done, 250));
  }
  await stopBackend(child);
  throw new Error("backend did not answer /health");
}

async function stopBackend(child: ChildProcess): Promise<void> {
  if (child.exitCode !== null) {
    return;
  }
  const exited = new Promise((done) => child.once("exit", done));
  child.kill();
  await exited;
}

const RECORDER = `(() => {
  const Native = window.EventSource;
  window.__ptSeen = [];
  window.EventSource = class extends Native {
    constructor(url, init) {
      super(url, init);
      const add = this.addEventListener.bind(this);
      this.addEventListener = (type, listener, options) =>
        add(type, (event) => {
          if (event.lastEventId) window.__ptSeen.push(Number(event.lastEventId));
          listener(event);
        }, options);
    }
  };
})();`;

const seenIds = (page: Page): Promise<number[]> =>
  page.evaluate(() => (window as unknown as { __ptSeen: number[] }).__ptSeen);

const h1 = (page: Page, name: string) =>
  page.getByRole("heading", { level: 1, name, exact: true });

test.describe("routes and static serving", () => {
  test("every nav route loads directly, on reload, and through nav clicks with back and forward", async ({
    page,
  }) => {
    for (const id of ROUTES) {
      await page.goto(`/${id}`);
      await expect(h1(page, titleOf(id))).toBeVisible();
      await page.reload();
      await expect(h1(page, titleOf(id))).toBeVisible();
    }
    await page.goto("/markets");
    const nav = page.getByRole("navigation", { name: "Main navigation" });
    await nav.getByRole("link", { name: titleOf("spot"), exact: true }).click();
    await expect(page).toHaveURL(/\/spot$/);
    await nav.getByRole("link", { name: titleOf("wallet"), exact: true }).click();
    await expect(h1(page, titleOf("wallet"))).toBeVisible();
    await page.goBack();
    await expect(h1(page, titleOf("spot"))).toBeVisible();
    await page.goBack();
    await expect(h1(page, titleOf("markets"))).toBeVisible();
    await page.goForward();
    await expect(h1(page, titleOf("spot"))).toBeVisible();
  });

  test("an unknown page shows NotFound", async ({ page }) => {
    await page.goto("/no-such-page");
    await expect(h1(page, "Page not found")).toBeVisible();
  });

  test("/api/unknown is a JSON 404, and /health and /mcp are not the app", async ({ request }) => {
    const unknown = await request.get("/api/unknown");
    expect(unknown.status()).toBe(404);
    expect(unknown.headers()["content-type"]).toContain("application/json");
    expect(await unknown.text()).not.toContain("<!doctype");
    const health = await request.get("/health");
    expect(health.headers()["content-type"]).toContain("application/json");
    expect((await health.json()).status).toBe("ok");
    const mcp = await request.get("/mcp/");
    expect(mcp.headers()["content-type"]).not.toContain("text/html");
  });

  test("path traversal never serves files outside dist", async ({ request }) => {
    const traversal = [
      "/assets/..%2f..%2fpapertrading.db",
      "/assets/..%2F..%2Fpyproject.toml",
      "/%2e%2e/pyproject.toml",
      "/%2e%2e%2fpyproject.toml",
      "/%2e%2e/%2e%2e/pyproject.toml",
    ];
    for (const path of traversal) {
      const response = await request.get(path);
      const body = await response.text();
      expect(body, path).not.toContain("SQLite format 3");
      expect(body, path).not.toContain("[project]");
      expect(body, path).not.toContain("papertrading");
    }
  });

  test("hashed assets are immutable for a year, index.html is never cached", async ({
    request,
  }) => {
    const html = await (await request.get("/markets")).text();
    const assets = [...html.matchAll(/(?:src|href)="(\/assets\/[^"]+)"/g)].map((m) => m[1] ?? "");
    expect(assets.length).toBeGreaterThan(0);
    for (const asset of assets) {
      const cache = (await request.get(asset)).headers()["cache-control"] ?? "";
      expect(cache, asset).not.toBe("");
      expect(cache, asset).toContain("max-age=31536000");
      expect(cache, asset).toContain("immutable");
    }
    expect((await request.get("/")).headers()["cache-control"]).toBe("no-store");
    expect((await request.get("/markets")).headers()["cache-control"]).toBe("no-store");
    expect((await request.get("/runs/abc")).headers()["cache-control"]).toBe("no-store");
  });
});

test.describe("themes", () => {
  test.describe("system dark", () => {
    test.use({ colorScheme: "dark" });
    test("first load follows prefers-color-scheme: dark", async ({ page }) => {
      await page.goto("/markets");
      await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
    });
  });

  test.describe("system light", () => {
    test.use({ colorScheme: "light" });
    test("first load follows prefers-color-scheme: light", async ({ page }) => {
      await page.goto("/markets");
      await expect(page.locator("html")).toHaveAttribute("data-theme", "light");
    });
  });

  test("switching changes body and chrome backgrounds, and reload keeps the choice", async ({
    page,
  }) => {
    await page.goto("/spot");
    const bgs = () =>
      page.evaluate(() => [
        getComputedStyle(document.body).backgroundColor,
        getComputedStyle(document.querySelector(".nav")!).backgroundColor,
        getComputedStyle(document.querySelector(".topbar")!).backgroundColor,
      ]);
    const before = await bgs();
    await page.getByRole("button", { name: /^Theme:/ }).click();
    const after = await bgs();
    expect(after[0], "body background").not.toBe(before[0]);
    expect(after[2], "top bar background").not.toBe(before[2]);
    const chosen = await page.evaluate(() => document.documentElement.dataset.theme);
    expect(chosen).toBe("dark");
    await page.reload();
    await expect(page.locator("html")).toHaveAttribute("data-theme", chosen ?? "");
    expect(await bgs()).toEqual(after);
  });

  test("every visible shell colour comes from the token set, in both themes", async ({ page }) => {
    await page.goto("/markets");
    const sample = async () =>
      page.evaluate((names) => {
        const probe = document.createElement("i");
        document.body.append(probe);
        const root = getComputedStyle(document.documentElement);
        const allowed = new Map<string, string>();
        for (const name of names) {
          probe.style.color = root.getPropertyValue(name).trim();
          allowed.set(getComputedStyle(probe).color, name);
        }
        probe.remove();
        const theme = document.documentElement.dataset.theme ?? "light";
        const transparent = "rgba(0, 0, 0, 0)";
        const bad: string[] = [];
        for (const el of Array.from(document.querySelectorAll<HTMLElement>(".shell, .shell *"))) {
          if (el.getClientRects().length === 0) continue;
          const cs = getComputedStyle(el);
          const label = `${el.tagName.toLowerCase()}.${el.className || ""}:${(el.textContent ?? "").trim().slice(0, 20)}`;
          const checks: [string, string][] = [["color", cs.color]];
          if (cs.backgroundColor !== transparent) checks.push(["background", cs.backgroundColor]);
          if (parseFloat(cs.borderTopWidth) > 0) checks.push(["border", cs.borderTopColor]);
          for (const [prop, value] of checks) {
            if (!allowed.has(value)) bad.push(`${theme} ${prop} ${value} on ${label}`);
          }
        }
        return bad;
      }, [...TOKENS]);
    const light = await sample();
    await page.getByRole("button", { name: /^Theme:/ }).click();
    const dark = await sample();
    expect([...light, ...dark]).toEqual([]);
  });
});

test.describe("languages", () => {
  test("switching to es changes the shell text; no English leftovers; numbers follow the locale", async ({
    page,
  }) => {
    const en = readJson("en");
    const es = readJson("es");
    const esWords = new Set(wordsOf(leaves(es).join(" ")));
    const enOnly = new Set(wordsOf(leaves(en).join(" ")).filter((w) => !esWords.has(w)));
    expect(esWords.size).toBeGreaterThan(0);
    expect(enOnly.size).toBeGreaterThan(0);

    await page.goto("/spot");
    await page.getByRole("combobox", { name: "Language" }).selectOption("es");
    await expect(page.getByRole("link", { name: "Mercados" })).toBeVisible();
    const text = await page.locator(".shell").innerText();
    const leftovers = [...new Set(wordsOf(text).filter((w) => enOnly.has(w)))];
    expect(leftovers, "English words left in the Spanish shell").toEqual([]);

    expect(formatNumber(1234.5, "en-US")).toBe("1,234.5");
    expect(formatNumber(1234.5, "es-ES")).toBe("1.234,5");
  });

  test("the en and es key sets are equal", () => {
    const keys = (obj: Record<string, unknown>, prefix = ""): string[] =>
      Object.entries(obj).flatMap(([k, v]) =>
        v && typeof v === "object"
          ? keys(v as Record<string, unknown>, `${prefix}${k}.`)
          : [`${prefix}${k}`],
      );
    expect(keys(readJson("es")).sort()).toEqual(keys(readJson("en")).sort());
  });
});

test.describe("admin session", () => {
  test("the startup link sets an HttpOnly, SameSite cookie and drops the token from the URL", async ({
    page,
    context,
    request,
  }) => {
    const token = adminToken();
    const seen: string[] = [];
    page.on("framenavigated", (frame) => {
      if (frame === page.mainFrame()) seen.push(frame.url());
    });

    const redirect = await request.get(`/?token=${token}`, { maxRedirects: 0 });
    expect(redirect.status()).toBe(303);
    const setCookie = redirect.headers()["set-cookie"] ?? "";
    expect(setCookie).toContain("pt_admin=");
    expect(setCookie).toMatch(/HttpOnly/i);
    expect(setCookie).toMatch(/SameSite=/i);

    await page.goto(`/?token=${token}`);
    await expect(page).toHaveURL(/\/markets$/);
    expect(page.url()).not.toContain("token");
    expect(seen.filter((url) => url.includes(token))).toEqual([]);
    const back = await page.goBack();
    expect(back === null || !back.url().includes(token)).toBe(true);

    const cookie = (await context.cookies()).find((c) => c.name === "pt_admin");
    expect(cookie?.httpOnly).toBe(true);
    expect(["Strict", "Lax"]).toContain(cookie?.sameSite);
    await page.goto("/markets");
    await expect(page.locator(".admin-state")).toHaveText("Admin");

    const settings = await (await page.request.get("/api/settings")).text();
    expect(settings).toContain('"admin":true');
    expect(settings).not.toContain(token);
  });

  test("a wrong token gives no cookie and the app shows not admin", async ({
    page,
    context,
    request,
  }) => {
    const wrong = "x".repeat(43);
    const response = await request.get(`/?token=${wrong}`, { maxRedirects: 0 });
    // Lead decision (F18 fix): with the web app, a wrong link redirects to the shell, no cookie.
    expect(response.status()).toBe(303);
    expect(response.headers()["location"]).toBe("/?admin=invalid");
    expect(response.headers()["set-cookie"] ?? "").not.toContain("pt_admin");
    expect(await response.text()).not.toContain(adminToken());
    await page.goto(`/?token=${wrong}`);
    await expect(page.locator(".admin-invalid")).toHaveText("The admin link was not valid.");
    expect(page.url()).not.toContain("admin=invalid");
    expect(page.url()).not.toContain(wrong);
    expect((await context.cookies()).find((c) => c.name === "pt_admin")).toBeUndefined();
    await page.goto("/markets");
    await expect(page.locator(".admin-state")).toHaveText("Not admin");
  });
});

test.describe("keyboard and accessibility", () => {
  test("every shell control is reached by Tab with a visible outline; the skip link works", async ({
    page,
  }) => {
    await page.goto("/markets");
    const candidates = await page.evaluate(() => {
      const found = Array.from(
        document.querySelectorAll<HTMLElement>(
          ".shell a[href], .shell button, .shell select, .shell input, .shell textarea, .shell [tabindex]",
        ),
      ).filter(
        (el) =>
          el.tabIndex >= 0 && !(el as HTMLButtonElement).disabled && el.getClientRects().length > 0,
      );
      found.forEach((el, i) => (el.dataset.tid = String(i)));
      return found.map((el) => el.dataset.tid ?? "");
    });

    const visited: { id?: string; outline: number; style: string; label: string }[] = [];
    for (let i = 0; i < candidates.length + 3; i++) {
      await page.keyboard.press("Tab");
      visited.push(
        await page.evaluate(() => {
          const el = document.activeElement as HTMLElement;
          const cs = getComputedStyle(el);
          return {
            id: el.dataset.tid,
            outline: parseFloat(cs.outlineWidth),
            style: cs.outlineStyle,
            label: el.getAttribute("aria-label") || (el.textContent ?? "").trim() || el.tagName,
          };
        }),
      );
    }
    const reached = new Set(visited.map((v) => v.id));
    const missing = candidates.filter((id) => !reached.has(id));
    expect(missing, "controls never reached by Tab").toEqual([]);
    const noOutline = visited.filter((v) => v.id && !(v.outline > 0 && v.style !== "none"));
    expect(noOutline.map((v) => v.label), "focused without an outline").toEqual([]);

    await page.goto("/markets");
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/#main$/);
    await expect(page.locator("#main")).toBeFocused();
  });

  test("the shell has landmarks and labelled navigation", async ({ page }) => {
    await page.goto("/markets");
    await expect(page.getByRole("banner")).toBeVisible();
    await expect(page.getByRole("main")).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Main navigation" })).toBeVisible();
  });

  test("axe finds no violations on every route, in both themes", async ({ page }) => {
    const paths = [...ROUTES.map((id) => `/${id}`), "/no-such-page"];
    for (const path of paths) {
      await page.goto(path);
      const light = await new AxeBuilder({ page }).analyze();
      expect(light.violations.map((v) => `${path} ${v.id}`), "light").toEqual([]);
      await page.getByRole("button", { name: /^Theme:/ }).click();
      const dark = await new AxeBuilder({ page }).analyze();
      expect(dark.violations.map((v) => `${path} ${v.id}`), "dark").toEqual([]);
      await page.getByRole("button", { name: /^Theme:/ }).click();
    }
  });
});

test("live events reach the top bar within 2 s, and a backend restart neither loses nor repeats one", async ({
  page,
}) => {
  test.setTimeout(240_000);
  const shared = Number(process.env.PT_E2E_PORT ?? 0);
  let port = 20000 + Math.floor(Math.random() * 20000);
  if (port === shared) port += 1;
  const dataDir = mkdtempSync(join(tmpdir(), "pt-f18-live-"));
  const base = `http://127.0.0.1:${port}`;
  const running: { proc: ChildProcess | null } = { proc: null };

  const cancelOne = async (): Promise<{ id: number }> => {
    const placed = (await (
      await fetch(`${base}/api/orders`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ symbol: "BTCUSDT", side: "buy", type: "limit", quantity: "0.1", price: "100" }),
      })
    ).json()) as { order_id: number }[];
    const opened = placed[0];
    if (!opened) throw new Error("order was not placed");
    await fetch(`${base}/api/orders/${opened.order_id}`, { method: "DELETE" });
    const feed = (await (await fetch(`${base}/api/events?limit=1`)).json()) as {
      events: { id: number; kind: string }[];
    };
    const newest = feed.events[0];
    if (!newest) throw new Error("no event after the cancel");
    return { id: newest.id };
  };

  try {
    running.proc = await startBackend(port, dataDir);
    await page.addInitScript(RECORDER);
    await page.goto(`${base}/markets`);
    await expect(page.locator(".stream")).toHaveText("Live feed on", { timeout: 15_000 });

    const first = await cancelOne();
    await expect.poll(() => seenIds(page), { timeout: 2_000 }).toContain(first.id);
    await expect(page.locator(".latest-event")).toContainText("Order canceled", { timeout: 2_000 });

    await stopBackend(running.proc);
    running.proc = null;
    await expect(page.locator(".stream")).toHaveText("Reconnecting", { timeout: 15_000 });

    running.proc = await startBackend(port, dataDir);
    await expect(page.locator(".stream")).toHaveText("Live feed on", { timeout: 60_000 });

    const second = await cancelOne();
    expect(second.id).toBeGreaterThan(first.id);
    await expect.poll(() => seenIds(page), { timeout: 2_000 }).toContain(second.id);
    await expect(page.locator(".latest-event")).toContainText("Order canceled", { timeout: 2_000 });

    const ids = await seenIds(page);
    expect(ids.filter((id) => id === first.id), "earlier event count").toHaveLength(1);
    expect(ids.filter((id) => id === second.id), "new event count").toHaveLength(1);
    expect(new Set(ids).size, "duplicate ids received").toBe(ids.length);
  } finally {
    if (running.proc) await stopBackend(running.proc);
  }
});
