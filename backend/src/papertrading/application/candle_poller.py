"""Closed candles per symbol and timeframe, polled over REST and handed to the live runs.

After each candle boundary the poller waits DELAY_MS, then fetches the candles since the oldest
processed one. If the newest closed candle is not there yet, it retries with backoff. Runs get
the closed candles; each run decides what to do with them (see recovery.py). The clock and the
sleep are injected, so tests drive `poll` directly with a fake clock and no real waits.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Protocol

from papertrading.application.ports import TIMEFRAME_MS, ClosedCandleSource
from papertrading.domain.models import Candle

DELAY_MS = 2_000
RETRIES = 4
RETRY_S = 0.5
SLEEP_CHUNK_S = 1.0
logger = logging.getLogger("papertrading.poller")


def closed_time(now: int, step: int) -> int:
    """The open time of the newest candle that has closed by `now`."""
    return now // step * step - step


class CandleSubscriber(Protocol):
    @property
    def last_candle(self) -> int | None: ...

    async def on_candles(self, candles: list[Candle], now: int) -> None: ...


class CandlePoller:
    def __init__(
        self,
        symbol: str,
        timeframe: str,
        source: ClosedCandleSource,
        clock: Callable[[], int],
        sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
    ) -> None:
        self.symbol = symbol
        self.timeframe = timeframe
        self._step = TIMEFRAME_MS[timeframe]
        self._source = source
        self._clock = clock
        self._sleep = sleep
        self._subscribers: list[CandleSubscriber] = []

    @property
    def subscribers(self) -> list[CandleSubscriber]:
        return list(self._subscribers)

    def add(self, subscriber: CandleSubscriber) -> None:
        if subscriber not in self._subscribers:
            self._subscribers.append(subscriber)

    def remove(self, subscriber: CandleSubscriber) -> None:
        if subscriber in self._subscribers:
            self._subscribers.remove(subscriber)

    async def poll(self) -> None:
        """Fetch the closed candles and hand them to every subscriber. Retries while the newest
        closed candle is missing. A subscriber that fails does not stop the others."""
        if not self._subscribers:
            return
        now = self._clock()
        expected = closed_time(now, self._step)
        start = min(
            s.last_candle if s.last_candle is not None else expected for s in self._subscribers
        )
        candles = await self._fetch(start, now)
        attempt = 0
        while expected > start and not any(c.t == expected for c in candles) and attempt < RETRIES:
            await self._sleep(RETRY_S * 2**attempt)
            attempt += 1
            candles = await self._fetch(start, self._clock())
        now = self._clock()
        closed = [c for c in candles if c.t + self._step <= now]
        for subscriber in list(self._subscribers):
            try:
                await subscriber.on_candles(closed, now)
            except Exception:
                logger.exception(
                    "live run failed on %s %s; it will retry", self.symbol, self.timeframe
                )

    async def run(self) -> None:
        """The production loop: sleep to each boundary plus DELAY_MS, then poll. Sleeps in short
        steps so a clock jump is seen soon after it happens."""
        while True:
            now = self._clock()
            due = (now // self._step + 1) * self._step + DELAY_MS
            while (remaining := due - self._clock()) > 0:
                await self._sleep(min(remaining / 1000, SLEEP_CHUNK_S))
            try:
                await self.poll()
            except Exception:
                logger.exception("candle poll failed for %s %s", self.symbol, self.timeframe)

    async def _fetch(self, start: int, now: int) -> list[Candle]:
        return await self._source.fetch_candles(self.symbol, self.timeframe, start, now + 1)
