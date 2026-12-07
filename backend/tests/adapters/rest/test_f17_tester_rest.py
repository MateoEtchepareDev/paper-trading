"""F17 tester over HTTP: two SSE clients at once get the same events, live; a Last-Event-ID older
than retention is resumed from the oldest kept event (and nothing says events were pruned); a
negative since_id is refused on the REST route.

Reuses the wiring, the ASGI stream driver and the frame parser of test_f17_rest."""

from fastapi.testclient import TestClient
from test_f17_rest import Stream, Wired, _draft, _frames, api, wired  # noqa: F401

from papertrading.main import create_app

HEADERS = {"host": "127.0.0.1:8710"}
PATH = "/api/events/stream"


async def test_two_clients_at_once_get_the_same_events_live(wired: Wired) -> None:  # noqa: F811
    app = create_app(wired.services)
    headers = {**HEADERS, "last-event-id": "0"}
    async with Stream(app, PATH, headers) as first, Stream(app, PATH, headers) as second:
        wired.feed.record([_draft("risk_stop", "one"), _draft("order_filled", "two")])
        raw_a = await first.until("two")
        raw_b = await second.until("two")
        wired.feed.record([_draft("gap", "three")])
        raw_a = await first.until("three")
        raw_b = await second.until("three")
    frames_a, frames_b = _frames(raw_a), _frames(raw_b)
    assert [f["id"] for f in frames_a] == [1, 2, 3]
    assert frames_a == frames_b


async def test_last_event_id_older_than_retention_resumes_from_the_oldest_kept(
    wired: Wired,  # noqa: F811
) -> None:
    app = create_app(wired.services)
    wired.feed.record([_draft("risk_stop", f"e{i}") for i in range(1, 6)])  # ids 1..5
    pruned = wired.feed.store.prune(2)  # retention keeps the last 2: ids 4 and 5
    assert pruned == 3
    async with Stream(app, PATH, {**HEADERS, "last-event-id": "1"}) as stream:
        raw = await stream.until("e5")
    # Changed by lead decision 5: the first frame is the gap notice, then 4 and 5.
    notice, _, rest = raw.partition("\n\n")
    print(f"\nLast-Event-ID 1 after pruning: gap={notice!r}")
    assert stream.status == 200
    assert notice == ("event: gap\ndata: events 2..3 were pruned; the oldest kept is 4")
    frames = _frames(rest)
    assert [f["id"] for f in frames] == [4, 5]
    assert all(f["event"] == "risk_stop" for f in frames)


def test_rest_since_id_must_not_be_negative(api: TestClient) -> None:  # noqa: F811
    response = api.get("/api/events", params={"since_id": -1})
    print(f"\nsince_id=-1 REST status={response.status_code} body={response.text}")
    # Tightened for lead decision 4: a negative since_id is invalid_request, as through MCP.
    assert response.status_code == 400
    assert "invalid_request" in response.text
