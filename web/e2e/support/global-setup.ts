/* Runs once before the research tests: seeds the stored BTCUSDT candles the backtests read. The
   seed script is plain Python with no network access. */
import { execFileSync } from "node:child_process";
import { resolve } from "node:path";

export default function globalSetup(): void {
  const repo = resolve(process.cwd(), "..");
  const script = resolve(process.cwd(), "e2e", "support", "seed-candles.py");
  execFileSync("uv", ["run", "python", script, process.env.PT_E2E_DATA ?? ""], {
    cwd: repo,
    stdio: "inherit",
  });
}
