"""Start the forward paper tests that are not running yet (safe to run again).

H8: ens_sma_vt@1 on 4h, 4 coins, 150 USDT each.
H6: built-in trade agent (neutral brief), BTC/ETH/SOL, 200 USDT.
H9: built-in supervisor agent choosing between donchian_vt@2 and ens_sma_vt@1, 200 USDT.
Needs the person to have raised the live-run limit and set the model connection.
Usage: python research/start_live.py
"""

import json
import urllib.request

API = "http://127.0.0.1:8710/api"
H6_BRIEF = (
    "Trade BTCUSDT, ETHUSDT and SOLUSDT on spot (long or cash). Goal: a better risk-adjusted "
    "return than holding these coins over the coming weeks. You wake every 4 hours; trading is "
    "optional on each wake. Fees are 0.1% per trade, so avoid overtrading. Keep a stop for "
    "every position."
)
H9_BRIEF = (
    "Choose which allowed strategy runs on BTCUSDT, ETHUSDT and SOLUSDT, or run none. Goal: a "
    "better risk-adjusted return than holding these coins over the coming weeks. You wake every "
    "4 hours; changing nothing is a valid decision. Each start and stop costs fees."
)


def call(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data, {"content-type": "application/json"}, method=method)
    try:
        return json.load(urllib.request.urlopen(req, timeout=120))
    except urllib.error.HTTPError as e:
        return {"error": json.load(e)}


def main() -> None:
    model = call("GET", "/settings/model")
    print("model ready:", model.get("builtin_ready"), "| live limit:", call("GET", "/settings")["limits"])
    live = call("GET", "/live")
    running = {(r["label"], r["symbol"]) for r in live if r["status"] == "running"}
    for sym in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"):
        if ("ens_sma_vt@1", sym) in running:
            print("H8", sym, "already running")
            continue
        d = call("POST", "/live", {"symbol": sym, "timeframe": "4h", "quote": "150",
                                   "strategy": "ens_sma_vt", "params": {"tv": 0.5}, "stop_loss_pct": "40"})
        print("H8", sym, d.get("run_id"), d.get("error"))

    agents = call("GET", "/agents")
    live_agents = {a.get("instructions") for a in agents if a.get("status") not in ("stopped", "ended")}
    common = {"symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT"], "quote": "200", "timeframe": "4h",
              "driver": "builtin", "call_cap": 40}
    if not model.get("builtin_ready"):
        print("agents: model not set by the person yet; skipped")
        return
    if H6_BRIEF not in live_agents:
        d = call("POST", "/agents", {**common, "kind": "trade", "instructions": H6_BRIEF})
        print("H6", d.get("agent_id"), d.get("error"))
    if H9_BRIEF not in live_agents:
        d = call("POST", "/agents", {**common, "kind": "supervise", "instructions": H9_BRIEF,
                                     "strategies": [{"strategy": "donchian_vt", "version": 2},
                                                    {"strategy": "ens_sma_vt", "version": 1}],
                                     "min_run_hours": 72, "max_children": 3})
        print("H9", d.get("agent_id"), d.get("error"))


if __name__ == "__main__":
    main()
