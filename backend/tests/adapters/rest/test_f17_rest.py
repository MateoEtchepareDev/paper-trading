"""F17 REST: the feed and alerts routes (AC2 over HTTP), the admin-only webhook (AC5), and the SSE
stream (AC6): live events, resume with Last-Event-ID, keep-alives, and the host and origin checks.

The stream is driven through the ASGI app directly, because the test client waits for a response
to finish and an SSE stream never does. The driver closes the stream by sending a disconnect."""

import asyncio
import dataclasses
import json
from collections.abc import Iterator, MutableMapping
from decimal import Decimal as D
from pathlib import Path
from typing import Any

import pytest
from application.paper_support import Clock, QueueStream, catalog_for
from fastapi import FastAPI
from fastapi.testclient import TestClient
from rest_support import ADMIN_TOKEN, BASE_URL, make_services

import papertrading.adapters.inbound.rest.routes.events as events_routes
from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import SqliteFeedStore
from papertrading.adapters.outbound.storage.trading_store import SqliteTradingStore
from papertrading.application.alerts import AlertService, WebhookSender
from papertrading.application.events import EventFeed
from papertrading.application.paper_book import PaperBook
from papertrading.application.ports import Ticker
from papertrading.main import create_app
from papertrading.services import Services

AUTH = {"authorization": f"Bearer {ADMIN_TOKEN}"}


class NoTicker:
    async def fetch_ticker(self, symbol: str) -> Ticker:
        raise RuntimeError("no ticker in this test")

    async def fetch_tickers(self) -> list[Ticker]:
        return []

    async def fetch_trades(self, symbol: str, limit: int) -> list[Any]:
        return []


class SilentNotifier:
    async def post(self, url: str, payload: Any) -> None:
        return None


@dataclasses.dataclass
class Wired:
    services: Services
    feed: EventFeed
    alerts: AlertService
    clock: Clock


@pytest.fixture
def wired(tmp_path: Path) -> Iterator[Wired]:
    base = make_services(tmp_path / "db.sqlite")
    clock = Clock(1_000_000)
    db = Database(tmp_path / "db.sqlite")

    async def catalog() -> Any:
        return await catalog_for({})

    book = PaperBook(SqliteTradingStore(db), QueueStream, catalog, clock, {"USDT": D("10000")})
    feed_store = SqliteFeedStore(db)
    feed = EventFeed(feed_store, clock)
    sender = WebhookSender(SilentNotifier(), feed, feed_store, clock)  # pyright: ignore[reportArgumentType]
    alerts = AlertService(feed_store, feed, book, NoTicker(), clock, sender)  # pyright: ignore[reportArgumentType]
    services = dataclasses.replace(base, feed=feed, alerts=alerts)
    yield Wired(services, feed, alerts, clock)
    db.close()


@pytest.fixture
def api(wired: Wired) -> Iterator[TestClient]:
    with TestClient(create_app(wired.services), base_url=BASE_URL) as client:
        yield client


def _draft(kind: str, message: str) -> Any:
    from papertrading.domain.live.events import EventKind, draft

    return draft(EventKind(kind), 1_000_000, "L-rest0001", message)


def test_events_route_pages_and_rejects_unknown_kinds(api: TestClient, wired: Wired) -> None:
    wired.feed.record([_draft("risk_stop", f"stop {i}") for i in range(5)])
    page = api.get("/api/events", params={"limit": 2}).json()
    assert [e["id"] for e in page["events"]] == [4, 5]
    assert page["next_since_id"] == 5
    assert (
        api.get("/api/events", params={"since_id": 0, "limit": 100}).json()["events"][0]["message"]
        == "stop 0"
    )
    gone = api.get("/api/events", params={"kinds": "nope"})
    assert gone.status_code == 400
    assert gone.json()["error"]["hint"]


def test_webhook_is_admin_only_and_only_its_host_is_shown(api: TestClient) -> None:
    url = "https://hooks.example.com/services/SECRET-PATH"
    assert api.put("/api/settings/webhook", json={"url": url}).status_code == 401
    assert api.delete("/api/settings/webhook").status_code == 401
    set_ = api.put("/api/settings/webhook", json={"url": url}, headers=AUTH)
    assert set_.status_code == 200
    assert set_.json() == {"webhook_host": "hooks.example.com"}
    assert "SECRET" not in set_.text
    listing = api.get("/api/alerts")
    assert listing.json()["webhook_host"] == "hooks.example.com"
    assert "SECRET" not in listing.text
    bad = api.put("/api/settings/webhook", json={"url": "ftp://x.example"}, headers=AUTH)
    assert bad.status_code == 400
    cleared = api.delete("/api/settings/webhook", headers=AUTH)
    assert cleared.json() == {"webhook_host": None}


def test_alerts_add_list_remove_and_the_notify_rule(api: TestClient) -> None:
    added = api.post(
        "/api/alerts",
        json={"symbol": "btcusdt", "condition": "price_above", "value": "70000"},
    )
    assert added.status_code == 200, added.text
    alert_id = added.json()["alert_id"]
    assert added.json()["symbol"] == "BTCUSDT"
    listed = api.get("/api/alerts").json()
    assert [a["alert_id"] for a in listed["alerts"]] == [alert_id]
    rule = api.put("/api/alerts/notify", json={"kinds": ["risk_stop"], "min_severity": "warning"})
    assert rule.json()["rule"] == {"kinds": ["risk_stop"], "min_severity": "warning"}
    gone = api.delete(f"/api/alerts/{alert_id}")
    assert gone.status_code == 200 and gone.json()["alerts"] == []
    missing = api.delete(f"/api/alerts/{alert_id}")
    assert missing.status_code == 404


class Stream:
    """Runs the app for one GET request. `read` returns what the server sent so far."""

    def __init__(self, app: FastAPI, path: str, headers: dict[str, str]) -> None:
        self._app = app
        self._path = path
        self._headers = headers
        self._chunks: asyncio.Queue[bytes] = asyncio.Queue()
        self._gone = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self.status: int | None = None
        self.buffer = ""

    async def __aenter__(self) -> "Stream":
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": self._path,
            "raw_path": self._path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": [(k.lower().encode(), v.encode()) for k, v in self._headers.items()],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8710),
        }
        self._task = asyncio.get_running_loop().create_task(
            self._app(scope, self._receive, self._send)
        )  # type: ignore[arg-type]
        return self

    async def __aexit__(self, *exc: object) -> None:
        self._gone.set()
        if self._task is not None:
            await asyncio.wait_for(self._task, 5)

    async def _receive(self) -> dict[str, Any]:
        await self._gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = int(message["status"])
        elif message["type"] == "http.response.body" and message.get("body"):
            await self._chunks.put(bytes(message["body"]))

    async def until(self, text: str, seconds: float = 5.0) -> str:
        """Read chunks until `text` appears in the stream; returns everything read so far."""

        async def pump() -> None:
            while text not in self.buffer:
                self.buffer += (await self._chunks.get()).decode()

        await asyncio.wait_for(pump(), seconds)
        return self.buffer


def _frames(raw: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for block in raw.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields:
            out.append(
                {"id": int(fields["id"]), "event": fields["event"], **json.loads(fields["data"])}
            )
    return out


async def test_stream_sends_new_events_live_and_resumes_after_last_event_id(
    wired: Wired,
) -> None:
    app = create_app(wired.services)
    wired.feed.record([_draft("risk_stop", "first"), _draft("order_filled", "second")])
    headers = {"host": "127.0.0.1:8710", "last-event-id": "1"}
    async with Stream(app, "/api/events/stream", headers) as stream:
        raw = await stream.until("second")
        assert stream.status == 200
        assert [f["id"] for f in _frames(raw)] == [2]
        wired.feed.record([_draft("gap", "third")])
        raw = await stream.until("third")
    frames = _frames(raw)
    assert [f["id"] for f in frames] == [2, 3]
    assert frames[1]["event"] == "gap" and frames[1]["message"] == "third"
    assert frames[1]["severity"] == "warning"


async def test_stream_without_last_event_id_starts_at_the_newest_event(
    wired: Wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events_routes, "KEEPALIVE_S", 0.02)
    monkeypatch.setattr(events_routes, "POLL_S", 0.01)
    app = create_app(wired.services)
    wired.feed.record([_draft("risk_stop", "old")])
    headers = {"host": "127.0.0.1:8710"}
    async with Stream(app, "/api/events/stream", headers) as stream:
        # A keep-alive proves the stream has taken its starting point; a fixed sleep raced.
        await stream.until(": keep-alive")
        wired.feed.record([_draft("run_failed", "new")])
        raw = await stream.until("new")
    assert [f["message"] for f in _frames(raw)] == ["new"]


async def test_stream_sends_keep_alive_comments(
    wired: Wired, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events_routes, "KEEPALIVE_S", 0.05)
    monkeypatch.setattr(events_routes, "POLL_S", 0.01)
    app = create_app(wired.services)
    async with Stream(app, "/api/events/stream", {"host": "127.0.0.1:8710"}) as stream:
        raw = await stream.until(": keep-alive")
    assert ": keep-alive\n\n" in raw


def test_stream_refuses_a_foreign_origin_or_host(api: TestClient) -> None:
    foreign = api.get("/api/events/stream", headers={"origin": "http://evil.example"})
    assert foreign.status_code == 403
    assert foreign.json()["error"]["code"] == "origin_not_allowed"
    wrong_host = api.get("/api/events/stream", headers={"host": "evil.example"})
    assert wrong_host.status_code == 421


def test_stream_last_event_id_must_be_a_number(api: TestClient) -> None:
    response = api.get("/api/events/stream", headers={"last-event-id": "abc"})
    assert response.status_code == 400
    assert "Last-Event-ID" in response.json()["error"]["message"]


def test_feed_routes_are_not_mounted_without_the_feed(tmp_path: Path) -> None:
    services = make_services(tmp_path / "plain.sqlite")
    with TestClient(create_app(services), base_url=BASE_URL) as client:
        response = client.get("/api/events")
    assert response.json()["error"]["code"] == "events_unavailable"
