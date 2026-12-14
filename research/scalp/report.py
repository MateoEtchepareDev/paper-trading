"""Summarise the live paper scalper: per lane and coin, trades, gross and net bps, P&L, and
what the same trades would earn at lower fee tiers.

Usage: uv run python research/scalp/report.py
"""

import json
import math
from collections import defaultdict
from pathlib import Path

P = Path(__file__).parent / "paper" / "trades.jsonl"


def summary(rows: list[dict]) -> str:
    n = len(rows)
    g = [r["gross_bps"] for r in rows]
    net = [r["net_bps"] for r in rows]
    mg, mn = sum(g) / n, sum(net) / n
    sd = math.sqrt(sum((x - mn) ** 2 for x in net) / (n - 1)) if n > 1 else 0
    t = mn / (sd / math.sqrt(n)) if sd else 0
    # VIP9-like: taker 1.7 bps, maker 0: per-side 5 -> 1.7, 2 -> 0
    vip9 = [r["gross_bps"] - _vip9_fee(r["fee_bps"]) for r in rows]
    wins = sum(x > 0 for x in net) / n
    usdt = sum(net) / 1e4 * 100
    return (f"n {n:5d}  gross {mg:+6.2f}  net {mn:+7.2f} (t {t:+6.1f}, hit {wins:.0%})  "
            f"P&L {usdt:+8.2f} USDT  at VIP9 {sum(vip9) / n:+6.2f}  at zero fee {mg:+6.2f}")


def _vip9_fee(fee_bps: float) -> float:
    return {10.0: 3.4, 7.0: 1.7, 4.0: 0.0}.get(fee_bps, fee_bps * 0.34)


def main() -> None:
    rows = [json.loads(x) for x in P.read_text(encoding="utf-8").splitlines() if x.strip()]
    by = defaultdict(list)
    for r in rows:
        by[r["lane"]].append(r)
        by[(r["lane"], r["sym"])].append(r)
    span = (max(r["t_out"] for r in rows) - min(r["t_in"] for r in rows)) / 3.6e6
    print(f"{len(rows)} trades over {span:.2f} h, 100 USDT each; bps per trade")
    for lane in sorted(k for k in by if isinstance(k, str)):
        print(f"{lane:12s} {summary(by[lane])}")
        for k in sorted(k for k in by if isinstance(k, tuple) and k[0] == lane):
            print(f"  {k[1]:9s}  {summary(by[k])}")


if __name__ == "__main__":
    main()
