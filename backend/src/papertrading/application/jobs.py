"""Background jobs: a backtest keeps running after the caller stops waiting."""

import asyncio
from collections.abc import Awaitable


class JobRunner:
    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[object]] = set()

    async def submit(self, job: Awaitable[object], max_wait_s: float) -> bool:
        """Run the job, wait up to max_wait_s, and return whether it finished in time."""
        task: asyncio.Task[object] = asyncio.ensure_future(job)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        done, _ = await asyncio.wait({task}, timeout=max_wait_s)
        return task in done
