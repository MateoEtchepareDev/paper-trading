"""H7 funding carry: run bot.funding_arb backtests on 4 coins x 3 periods, log to research/carry.jsonl.
Usage: python research/carry.py <tag> '<extra params json>'"""
import json, sys, urllib.request
from pathlib import Path
from lab import PERIODS
API = "http://127.0.0.1:8710/api/bots/backtest"
LOG = Path(__file__).parent / "carry.jsonl"
tag, extra = sys.argv[1], json.loads(sys.argv[2] if len(sys.argv) > 2 else "{}")
for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"):
    for per, (start, end) in PERIODS.items():
        if sym == "SOLUSDT" and per in ("full", "a"):
            start = "2021-03-01"
        body = {"bot": "funding_arb", "params": {"symbol": sym, "investment": "10000", **extra},
                "symbol": sym, "timeframe": "8h", "start": start, "end": end, "initial_quote": "10000"}
        req = urllib.request.Request(API, json.dumps(body).encode(), {"content-type": "application/json"})
        try:
            d = json.load(urllib.request.urlopen(req, timeout=900))
        except urllib.error.HTTPError as e:
            d = {"error": json.load(e)}
        n = d.get("bot_numbers", {})
        row = {"tag": tag, "sym": sym, "per": per, "start": start, "end": end, "state": d.get("state"),
               "periods": d.get("periods"), "ret_pct": round((float(d["equity"]) / 10000 - 1) * 100, 2) if "equity" in d else None,
               "funding": n.get("funding_collected"), "basis": n.get("basis_pnl"), "fees": n.get("fees"),
               "liq": d.get("liquidation_price"), "error": d.get("error"), "extra": extra}
        LOG.open("a").write(json.dumps(row) + "\n")
        print(tag, sym, per, row["state"], row["periods"], row["ret_pct"], flush=True)
