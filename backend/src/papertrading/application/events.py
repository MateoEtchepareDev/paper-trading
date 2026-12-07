"""EventFeed: the one ordered feed of what happened in the live part of the app (F17).

Producers that change state pass their drafts to their own store commit, so the event is saved
with the change. `record` is for events with no state change of their own (a stream going
stale, a price alert firing); it saves them in one transaction of their own.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from papertrading.application.ports import EventStore, FeedEvent
from papertrading.domain.live.events import SEVERITY_RANK, FeedDraft, Severity

RETENTION = 100_000
_DAY_MS = 86_400_000
_MAX_READ = 100


@dataclass(frozen=True, slots=True)
class Page:
    events: list[FeedEvent]
    next_since_id: int


class EventFeed:
    def __init__(
        self,
        store: EventStore,
        clock: Callable[[], int],
        retention: int = RETENTION,
    ) -> None:
        self._store = store
        self._clock = clock
        self._retention = retention
        self._pruned_at: int | None = None

    @property
    def store(self) -> EventStore:
        return self._store

    def record(self, drafts: Sequence[FeedDraft]) -> None:
        if not drafts:
            return
        with self._store.unit():
            self._store.append(list(drafts))

    def latest_id(self) -> int:
        return self._store.latest_id()

    def oldest_id(self) -> int | None:
        return self._store.oldest_id()

    def after(self, cursor: int, limit: int = _MAX_READ) -> list[FeedEvent]:
        return self._store.after(cursor, None, None, 0, limit)

    def page(
        self,
        since_id: int | None,
        kinds: frozenset[str] | None,
        source: str | None,
        min_severity: Severity | None,
        limit: int,
    ) -> Page:
        """Without `since_id`, the newest events. With it, the events after it, oldest first.
        `next_since_id` is the id to ask for next: the last event returned, or `since_id`."""
        size = max(1, min(limit, _MAX_READ))
        rank = 0 if min_severity is None else SEVERITY_RANK[min_severity]
        if since_id is None:
            events = self._store.tail(kinds, source, rank, size)
        else:
            events = self._store.after(since_id, kinds, source, rank, size)
        next_id = events[-1].id if events else (since_id or 0)
        return Page(events, next_id)

    def maintain(self) -> int:
        """Prune beyond the retention, at most once a day. Returns the number deleted."""
        now = self._clock()
        if self._pruned_at is not None and now - self._pruned_at < _DAY_MS:
            return 0
        self._pruned_at = now
        return self._store.prune(self._retention)
