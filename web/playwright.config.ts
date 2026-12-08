import { execFileSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { defineConfig, devices } from "@playwright/test";

/* The e2e run starts the real backend from the repo root, serving web/dist, on a free port with a
   temporary data directory, and a host sandbox that the backend's live runs use. Playwright stops
   both processes when the run ends. */
const repo = resolve(process.cwd(), "..");
/* Ask the OS for a free port (bind to 0). Random numbers could land in Windows' excluded port
   ranges (netsh interface ipv4 show excludedportrange), which fail with WinError 10013. */
function freePort(): string {
  const script =
    "const s=require('net').createServer();s.listen(0,'127.0.0.1',()=>{process.stdout.write(String(s.address().port));s.close()})";
  return execFileSync(process.execPath, ["-e", script], { encoding: "utf8" }).trim();
}

const port = process.env.PT_E2E_PORT ?? freePort();
const sandboxPort = process.env.PT_E2E_SANDBOX_PORT ?? freePort();
// The scripted OpenAI-compatible model for built-in agent sessions (F35): no real model is called.
const modelPort = process.env.PT_E2E_MODEL_PORT ?? freePort();
const dataDir = process.env.PT_E2E_DATA ?? mkdtempSync(join(tmpdir(), "pt-e2e-"));
process.env.PT_E2E_PORT = port;
process.env.PT_E2E_SANDBOX_PORT = sandboxPort;
process.env.PT_E2E_MODEL_PORT = modelPort;
process.env.PT_E2E_DATA = dataDir;

const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
  testDir: "e2e",
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  globalSetup: "./e2e/support/global-setup.ts",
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
      // The scripted model (web/e2e/support/fake-model.py): stopped with the run, like the sandbox.
      command: `uv run python web/e2e/support/fake-model.py ${modelPort}`,
      cwd: repo,
      port: Number(modelPort),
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
