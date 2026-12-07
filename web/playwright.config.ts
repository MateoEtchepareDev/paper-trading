import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { defineConfig, devices } from "@playwright/test";

/* The e2e run starts the real backend from the repo root, serving web/dist, on a free port with a
   temporary data directory, and a host sandbox that the backend's live runs use. Playwright stops
   both processes when the run ends. */
const repo = resolve(process.cwd(), "..");
const port = process.env.PT_E2E_PORT ?? String(20000 + Math.floor(Math.random() * 20000));
const sandboxPort = process.env.PT_E2E_SANDBOX_PORT ?? String(40000 + Math.floor(Math.random() * 20000));
const dataDir = process.env.PT_E2E_DATA ?? mkdtempSync(join(tmpdir(), "pt-e2e-"));
process.env.PT_E2E_PORT = port;
process.env.PT_E2E_SANDBOX_PORT = sandboxPort;
process.env.PT_E2E_DATA = dataDir;

const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: { baseURL, trace: "off" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: [
    {
      // The host sandbox that runs strategies for live runs (the same as tests/llm/harness.py).
      command: `uv run python -m pt_sandbox --listen tcp:127.0.0.1:${sandboxPort}`,
      cwd: repo,
      port: Number(sandboxPort),
      reuseExistingServer: false,
      timeout: 120_000,
      stdout: "ignore",
      stderr: "pipe",
    },
    {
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
        PT_SANDBOX_PORT: sandboxPort,
        // The offline market: no internet in the e2e run (see backend fake_market.py).
        PT_FAKE_MARKET: "1",
      },
    },
  ],
});
