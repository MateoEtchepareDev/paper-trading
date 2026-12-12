"""Research harness: runs strategy files through the app's REST API and logs compact results.

Usage:
  python research/lab.py run <strategy.py> <symbols,comma> <tf> [json params] [--tag H1]
  python research/lab.py table [tag]

Each backtest is a real app run (counted as an attempt by the overfitting guard).
Results go to research/results.jsonl, one line per run.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from pathlib import Path

API = "http://127.0.0.1:8710/api"
HERE = Path(__file__).parent
LOG = HERE / "results.jsonl"
PERIODS = {
    "full": ("2019-01-01", "2024-12-15"),  # whole in-sample (holdout starts 2024-12-15)
    "a": ("2019-01-01", "2021-12-31"),  # bull-heavy half
    "b": ("2022-01-01", "2024-12-15"),  # bear then recovery
}
KEEP = (
    "total_return_pct",
    "buy_and_hold_return_pct",
    "annual_return_pct",
    "max_drawdown_pct",
    "sharpe",
    "calmar",
    "round_trips",
    "win_rate_pct",
    "profit_factor",
    "deflated_sharpe",
    "t_stat",
    "fees_paid",
)


def post(path: str, body: dict) -> dict:
    req = urllib.request.Request(
        API + path, json.dumps(body).encode(), {"content-type": "application/json"}
    )
    try:
        return json.load(urllib.request.urlopen(req, timeout=900))
    except urllib.error.HTTPError as e:
        return {"error": json.load(e)}


MARKET = {"market": "spot"}


def backtest(code: str, symbol: str, tf: str, params: dict, period: str) -> dict:
    start, end = PERIODS[period]
    if symbol == "SOLUSDT" and period in ("full", "a"):
        start = "2021-03-01"  # SOL lists 2020-08; leave room for a 200-candle warmup
    d = post(
        "/runs?wait=590",
        {
            "symbol": symbol,
            "timeframe": tf,
            "start": start,
            "end": end,
            "code": code,
            "params": params,
            **MARKET,
        },
    )
    waited = 0
    while d.get("status") in ("queued", "running") and waited < 1200:
        time.sleep(10)
        waited += 10
        d = json.load(urllib.request.urlopen(f"{API}/runs/{d['run_id']}", timeout=60))
    if d.get("status") in ("queued", "running"):
        return {"error": f"hung: {d['run_id']} still {d['status']} after 30 min"}
    if d.get("error"):
        return {"error": d["error"]}
    m = d.get("metrics") or {}
    out = {k: (round(v, 3) if isinstance(v, float) else v) for k, v in m.items() if k in KEEP}
    out["run_id"] = d.get("run_id")
    for n in d.get("notices") or []:
        if n.get("code") == "orders_rejected":  # a strategy bug: the result does not count
            out["rejected"] = n["values"]["count"]
            out["first_rejected"] = n["values"].get("first_code")
    return out


def cmd_run(args: list[str]) -> None:
    tag = "untagged"
    if "--tag" in args:
        i = args.index("--tag")
        tag = args[i + 1]
        del args[i : i + 2]
    periods = ["full", "a", "b"]
    if "--periods" in args:
        i = args.index("--periods")
        periods = args[i + 1].split(",")
        del args[i : i + 2]
    if "--futures" in args:
        args.remove("--futures")
        MARKET.update({"market": "futures", "leverage": 1})
    path, symbols, tf = args[0], args[1].split(","), args[2]
    params = json.loads(args[3]) if len(args) > 3 else {}
    code = Path(path).read_text()
    with LOG.open("a") as f:
        for sym in symbols:
            for per in periods:
                r = backtest(code, sym, tf, params, per)
                row = {
                    "tag": tag,
                    "strategy": Path(path).stem,
                    "symbol": sym,
                    "tf": tf,
                    "period": per,
                    "params": params,
                    **r,
                }
                f.write(json.dumps(row) + "\n")
                f.flush()
                print(fmt(row))


def fmt(r: dict) -> str:
    if "error" in r:
        return (
            f"{r['strategy']:<18} {r['symbol']:<8} {r['tf']:<3} {r['period']:<4} ERROR {r['error']}"
        )
    return (
        f"{r['strategy']:<18} {r['symbol']:<8} {r['tf']:<3} {r['period']:<4} "
        f"ret {(r.get('total_return_pct') or 0):>9.1f}% "
        f"bh {(r.get('buy_and_hold_return_pct') or 0):>9.1f}% "
        f"dd {(r.get('max_drawdown_pct') or 0):>6.1f}% sh {(r.get('sharpe') or 0):>5.2f} "
        f"cal {(r.get('calmar') or 0):>5.2f} n {(r.get('round_trips') or 0):>4} "
        f"pf {r.get('profit_factor') or 0:>5.2f} dsr {r.get('deflated_sharpe') or 0:>4.2f} "
        f"{json.dumps(r['params']) if r['params'] else ''}"
        + (f"  REJECTED {r['rejected']} {r['first_rejected']}" if r.get("rejected") else "")
    )


def cmd_table(args: list[str]) -> None:
    tag = args[0] if args else None
    for line in LOG.read_text().splitlines():
        r = json.loads(line)
        if tag is None or r["tag"] == tag:
            print(fmt(r))


if __name__ == "__main__":
    {"run": cmd_run, "table": cmd_table}[sys.argv[1]](sys.argv[2:])
