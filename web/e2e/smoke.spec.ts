import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const adminToken = (): string =>
  readFileSync(join(process.env.PT_E2E_DATA ?? "", "admin_token"), "utf8").trim();

test("the shell loads at the root and goes to markets", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveURL(/\/markets$/);
  await expect(page.getByRole("navigation", { name: "Main navigation" })).toBeVisible();
  await expect(page.getByRole("heading", { level: 1, name: "Markets" })).toBeVisible();
});

test("a deep link survives a reload", async ({ page }) => {
  await page.goto("/runs");
  await expect(page.getByRole("heading", { level: 1, name: "Runs" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("heading", { level: 1, name: "Runs" })).toBeVisible();
});

test("the API still answers JSON next to the app", async ({ request }) => {
  const response = await request.get("/api/settings");
  expect(response.headers()["content-type"]).toContain("application/json");
  expect((await response.json()).admin).toBe(false);
});

test("the theme switch changes the colours and is kept after a reload", async ({ page }) => {
  await page.goto("/spot");
  await page.getByRole("button", { name: "Theme: Light" }).click();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(page.getByRole("button", { name: "Theme: Dark" })).toBeVisible();
});

test("the language switch changes the shell and is kept after a reload", async ({ page }) => {
  await page.goto("/spot");
  await page.getByRole("combobox", { name: "Language" }).selectOption("es");
  await expect(page.getByRole("link", { name: "Mercados" })).toBeVisible();
  await page.reload();
  await expect(page.getByRole("link", { name: "Mercados" })).toBeVisible();
});

test("the startup link makes the session admin", async ({ page }) => {
  await page.goto(`/?token=${adminToken()}`);
  await expect(page).toHaveURL(/\/markets$/);
  await expect(page.getByText("Admin", { exact: true })).toBeVisible();
});

test("the skip link is the first stop for the keyboard", async ({ page }) => {
  await page.goto("/markets");
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: "Skip to content" })).toBeFocused();
});

test("axe finds no accessibility violations in light and dark", async ({ page }) => {
  await page.goto("/markets");
  const light = await new AxeBuilder({ page }).analyze();
  expect(light.violations).toEqual([]);
  await page.getByRole("button", { name: "Theme: Light" }).click();
  const dark = await new AxeBuilder({ page }).analyze();
  expect(dark.violations).toEqual([]);
});
