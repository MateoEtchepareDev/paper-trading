"""F36: an external session's wake webhook. Each candle opens one agent_wake, the webhook posts it,
and a logged decision closes it, so the next candle must post a new webhook."""

from pathlib import Path
from typing import Any

from application.f31_support import build, request
from papertrading.adapters.outbound.storage.event_store import SqliteFeedStore
from papertrading.application.alerts import WebhookSender
from papertrading.application.events import EventFeed
from papertrading.domain.agent.journal import DecisionInput, check_decision
from papertrading.domain.live.events import DEFAULT_NOTIFY_KINDS, NotifyRule, Severity

HOOK = "https://hook.example.test/pt-agent-wake"
CANDLES = 5


def decision() -> DecisionInput:
    return check_decision("hold", "a reason", None, None, None, None, None)


class RecordingNotifier:
    def __init__(self) -> None:
        self.posts: list[list[str]] = []

    async def post(self, url: str, payload: Any) -> None:
        event = payload["event"]
        batch = event.get("batch", [event])
        self.posts.append([item["kind"] for item in batch])


async def test_each_candle_after_a_logged_decision_posts_a_new_wake_webhook(
    tmp_path: Path,
) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200", driver="external"))).record.config.agent_id
        store = SqliteFeedStore(h.db)
        store.set_webhook(HOOK)
        store.set_rule(NotifyRule(DEFAULT_NOTIFY_KINDS | {"agent_wake"}, Severity.INFO))
        notifier = RecordingNotifier()
        sender = WebhookSender(
            notifier, EventFeed(store, h.clock), store, h.clock, min_gap_s=0.0, poll_s=0.0
        )
        sender.prime()
        wakes_posted: list[int] = []
        for index in range(600, 600 + CANDLES):
            await h.tick(index)
            while await sender.pump():
                pass
            wakes_posted.append(sum(kinds.count("agent_wake") for kinds in notifier.posts))
            await h.agents.log_decision(aid, decision())
        assert wakes_posted == list(range(1, CANDLES + 1)), (
            f"one agent_wake webhook per candle expected, got cumulative {wakes_posted}"
        )
    finally:
        await h.close()


async def test_a_session_started_paused_and_resumed_posts_every_following_candle(
    tmp_path: Path,
) -> None:
    h = await build(tmp_path)
    try:
        aid = (await h.agents.start(request("200", driver="external"))).record.config.agent_id
        store = SqliteFeedStore(h.db)
        store.set_webhook(HOOK)
        store.set_rule(NotifyRule(DEFAULT_NOTIFY_KINDS | {"agent_wake"}, Severity.INFO))
        notifier = RecordingNotifier()
        sender = WebhookSender(
            notifier, EventFeed(store, h.clock), store, h.clock, min_gap_s=0.0, poll_s=0.0
        )
        sender.prime()
        await h.agents.pause(aid, "llm")
        await h.tick(600)
        await h.agents.resume(aid, "llm")
        wakes_posted: list[int] = []
        for index in range(601, 601 + CANDLES):
            await h.tick(index)
            while await sender.pump():
                pass
            wakes_posted.append(sum(kinds.count("agent_wake") for kinds in notifier.posts))
            await h.agents.log_decision(aid, decision())
        assert wakes_posted == list(range(1, CANDLES + 1)), wakes_posted
    finally:
        await h.close()
