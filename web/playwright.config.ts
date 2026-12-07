import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { defineConfig, devices } from "@playwright/test";

/* The e2e run starts the real backend from the repo root, serving web/dist, on a free port with a
   temporary data directory. Playwright stops the process when the run ends. */
const repo = resolve(process.cwd(), "..");
const port = process.env.PT_E2E_PORT ?? String(20000 + Math.floor(Math.random() * 20000));
const dataDir = process.env.PT_E2E_DATA ?? mkdtempSync(join(tmpdir(), "pt-e2e-"));
process.env.PT_E2E_PORT = port;
process.env.PT_E2E_DATA = dataDir;

const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: { baseURL, trace: "off" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: "uv run python -m papertrading",
    cwd: repo,
    url: `${baseURL}/health`,
    reuseExistingServer: false,
    timeout: 120_000,
    stdout: "ignore",
    stderr: "pipe",
    env: {
      PT_HOST: "127.0.0.1",
      PT_PORT: port,
      PT_DATA_DIR: dataDir,
    },
  },
});
