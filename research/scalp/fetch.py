"""Download Binance USDⓈ-M futures aggTrades daily dumps and store them as Parquet.

Usage: uv run python research/scalp/fetch.py 2026-11-24 2026-12-13
Writes research/scalp/hist/<SYMBOL>_<date>.parquet with columns ts (ms), price, qty, sell
(True when the buyer was the maker, so the taker sold).
"""

import io
import sys
import urllib.request
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
BASE = "https://data.binance.vision/data/futures/um/daily/aggTrades"
OUT = Path(__file__).parent / "hist"


def fetch(symbol: str, day: str) -> None:
    out = OUT / f"{symbol}_{day}.parquet"
    if out.exists():
        return
    url = f"{BASE}/{symbol}/{symbol}-aggTrades-{day}.zip"
    raw = urllib.request.urlopen(url, timeout=120).read()
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        with z.open(z.namelist()[0]) as f:
            head = f.read(20)
        has_header = head.startswith(b"agg")
        with z.open(z.namelist()[0]) as f:
            df = pd.read_csv(f, header=0 if has_header else None)
    df.columns = ["id", "price", "qty", "first", "last", "ts", "sell"][: len(df.columns)]
    df = df[["ts", "price", "qty", "sell"]]
    df["sell"] = df["sell"].astype(str).str.lower().isin(["true", "1"])
    df.to_parquet(out)
    print(f"{out.name}: {len(df)} trades", flush=True)


def main() -> None:
    start, end = date.fromisoformat(sys.argv[1]), date.fromisoformat(sys.argv[2])
    OUT.mkdir(parents=True, exist_ok=True)
    d = start
    while d <= end:
        for s in SYMBOLS:
            fetch(s, d.isoformat())
        d += timedelta(days=1)


if __name__ == "__main__":
    main()
