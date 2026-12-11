"""Run an app parameter sweep per symbol and print the Sharpe grid (rows: first param, cols: 2nd).

Usage: python research/sweep.py <saved strategy name> <symbols> <tf> '<grid json>' [x_param y_param]
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from datetime import UTC, datetime

from lab import API, HERE, post

START = {"SOLUSDT": "2021-03-01"}
END = "2024-12-15"


def ms(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=UTC).timestamp() * 1000)


def get(path: str) -> dict:
    return json.load(urllib.request.urlopen(API + path, timeout=60))


def main() -> None:
    name, symbols, tf, grid = (
        sys.argv[1],
        sys.argv[2].split(","),
        sys.argv[3],
        json.loads(sys.argv[4]),
    )
    xs, ys = list(grid)[:2]
    for sym in symbols:
        if "=" in sym:  # SYMBOL=sweep_id: show a finished sweep again
            sym, sid = sym.split("=")
            d = {"sweep_id": sid}
        else:
            d = None
        body = {
            "symbol": sym,
            "timeframe": tf,
            "start": ms(START.get(sym, "2019-01-01")),
            "end": ms(END),
            "strategy": name,
            "grid": grid,
        }
        d = d or post("/sweeps", body)
        if "error" in d:
            print(sym, d["error"])
            continue
        sid = d["sweep_id"]
        while (s := get(f"/sweeps/{sid}"))["status"] in ("running", "queued", "pending"):
            time.sleep(5)
        rows = s.get("table") or s.get("rows") or []
        cell = {}
        for r in rows:
            p = r.get("params", {})
            m = get(f"/runs/{r['run_id']}").get("metrics") or {}
            r["metrics"] = {
                k: m.get(k)
                for k in ("sharpe", "max_drawdown_pct", "total_return_pct", "round_trips")
            }
            cell[(p.get(xs), p.get(ys))] = (m.get("sharpe"), m.get("max_drawdown_pct"))
        with open(HERE / "sweeps.jsonl", "a") as f:
            f.write(
                json.dumps({"sweep_id": sid, "symbol": sym, "tf": tf, "name": name, "rows": rows})
                + "\n"
            )
        print(f"\n{sym} {tf} sweep {sid} status={s['status']} warnings={s.get('warnings')}")
        print(f"{xs}\\{ys} " + " ".join(f"{y:>11}" for y in grid[ys]))
        for x in grid[xs]:
            line = []
            for y in grid[ys]:
                sh, dd = cell.get((x, y), (None, None))
                line.append(
                    f"{sh:5.2f}/{dd:4.0f}" if sh is not None and dd is not None else f"{'-':>11}"
                )
            print(f"{x:>8} " + " ".join(f"{c:>11}" for c in line))


if __name__ == "__main__":
    main()
