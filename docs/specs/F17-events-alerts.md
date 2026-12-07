# F17 Events and alerts

Status: **done** (2026-12-08). Requirements: R16 (and R17: Binance price alerts). Depends on F15 and F16.

## Goal

Everything that happens in the live part of the app becomes one ordered event feed: fills, risk stops, gaps, failures, stale streams and price alerts. The LLM reads it through MCP, the web app gets it live (browser notifications come with the web app), and, if the person sets one, a webhook URL receives the important ones.

## Decisions

- **One feed.** A new append-only `events` table has `id` (increasing; the cursor), `time`, `kind`, `severity` (`info`, `warning`, `critical`), `source` (`paper`, a live run id, an alert id, `system`), a one-line `message` and `data` (JSON).
  - Producers write to it **in the same transaction** as the change they describe: the F15 paper book, the F16 live runs, the stream status and the alerts. So an event exists only if its change was saved.
  - The existing `account_events` and `live_events` stay as they are.
- **Kinds and default severity:**
  - `order_filled` and `order_partially_filled` (info);
  - `order_canceled`, `order_expired` and `order_rejected` (info);
  - `risk_stop` (warning);
  - `run_started` and `run_stopped` (info);
  - `run_failed` (critical);
  - `gap` and `matching_paused` (warning);
  - `stream_stale` and `stream_recovered` (warning, info);
  - `price_alert` (info);
  - `webhook_failed` (warning).
- **Price alerts (Binance):** `price_above`, `price_below`, `change_up_pct`, `change_down_pct` (24-hour change), per symbol.
  - Each is `once` (removed after it fires) or `repeat` with a cooldown (default 1 hour).
  - They are checked on the last trade price from the F14 stream; the symbol is subscribed while an alert is active.
  - The 24-hour change uses the F15 ticker, refreshed at most every 60 s.
  - At most 50 active alerts.
- **What notifies.** An alert rule (one row in settings) lists the kinds and the minimum severity that notify. Default: `risk_stop`, `run_failed`, `gap`, `price_alert` and fills of live runs. Everything is always in the feed; the rule only decides what is pushed.
- **Webhook** (`outbound/notify/webhook.py`, httpx):
  - **The person sets the URL** (admin route; not MCP), because it sends data out of the computer. Only `http` or `https`, and the URL is never shown in full in MCP output (host only).
  - Each notifying event is a `POST` of JSON `{"text": message, "content": message, "event": {...}}`. `text` works for Slack and `content` for Discord.
  - It is sent from a background queue, so it never blocks trading: 5 s timeout, 3 tries with backoff, at most 1 message a second (extra messages are batched into one).
  - A final failure writes a `webhook_failed` event, which never itself triggers a webhook.
- **Live push for the web app:** `GET /api/events/stream`, Server-Sent Events with `Last-Event-ID` resume from the cursor, behind the F13 host and origin checks. A keep-alive comment every 15 s.
- **Retention:** keep the last 100,000 events; older ones are pruned once a day.

## Files

```
backend/src/papertrading/domain/live/events.py            # kinds, severities, alert rules, price alert checks (pure)
backend/src/papertrading/application/events.py            # EventFeed: append (inside a unit of work), read since cursor, subscribe
backend/src/papertrading/application/alerts.py            # U15: price alerts, notify rule, webhook dispatch queue
backend/src/papertrading/application/ports.py             # + EventStore, AlertStore, Notifier
backend/src/papertrading/adapters/outbound/storage/event_store.py   # migration 6
backend/src/papertrading/adapters/outbound/notify/webhook.py
backend/src/papertrading/adapters/inbound/mcp/event_tools.py        # get_events, set_alerts
backend/src/papertrading/adapters/inbound/rest/routes/events.py     # /api/events, /api/events/stream, /api/alerts; admin: PUT /api/settings/webhook
backend/src/papertrading/application/{paper_book,live_control,live_runner,live_matching}.py   # write feed events in their transactions
backend/tests/...
```

## MCP tools (22 in total)

| Tool | Arguments | Result summary |
|---|---|---|
| `get_events` | since_id?, kinds?, source?, min_severity?, limit (default 30, max 100) | one line per event (`#812 12:31:05 warning risk_stop L-1a2b3c4d: loss 5% hit at equity 94.8 USDT, base sold`), then `next since_id=812` |
| `set_alerts` | action (`list`, `add`, `remove`, `notify`), then for `add`: symbol, condition, value, mode?, cooldown_min?; for `remove`: alert_id; for `notify`: kinds?, min_severity? | the alerts or the rule after the change; the webhook only as `webhook: set (hooks.slack.com)` or `webhook: none` |

REST: `GET /api/events` (same filters), `GET /api/events/stream` (SSE), `GET|POST|DELETE /api/alerts`, `PUT /api/alerts/notify`; admin: `PUT /api/settings/webhook`, `DELETE /api/settings/webhook`.

## Tasks

1. Builder: feed, producers, alerts, webhook queue, SSE, tools and routes, with tests.
2. Tester: ordering and exactly-once under crashes, webhook behaviour with a local test server, SSE resume.

## Acceptance criteria

- **AC1** Producers: a paper fill, a live run's start, fill, risk stop and failure, a gap, `matching_paused` and a stale stream each appear once in the feed, in commit order, with the right kind, severity and source. A failing commit leaves no event (same transaction).
- **AC2** `get_events` pages with `since_id` without gaps or repeats under concurrent writes; the filters work; the output limits hold.
- **AC3** Price alerts: `price_above` and `price_below` fire on the first trade beyond the level (not on a touch); `change_up_pct` and `change_down_pct` fire from the ticker; `once` is removed after it fires; `repeat` respects the cooldown; the 51st alert is rejected; invalid values give hints.
- **AC4** Webhook (against a local test HTTP server): the notifying kinds are posted with `text` and `content`; others are not; 3 tries on 500 and then `webhook_failed`, which is not posted; a 1 s rate limit with batching; a timeout does not block trading (a fill is processed while the webhook hangs).
- **AC5** Only the person can set the webhook (401 without the admin token; no MCP tool); MCP shows only its host.
- **AC6** SSE: a client gets new events live, resumes with `Last-Event-ID` without loss or repeats, gets keep-alives, and is refused with a foreign Origin or Host.
- **AC7** Retention prunes beyond 100,000 events and keeps the cursor increasing.
- **AC8** All gates are clean. The architecture test passes (httpx only in adapters).

## Progress

- 2026-12-08: spec written. Builder started.
- 2026-12-08: built. 1,096 tests pass (48 new). Builder choices, accepted:
  - `live_fill` is a notify pseudo-kind.
  - Batched webhook payloads use `event = {"batch": [...]}`.
  - SSE polls the feed by id every 0.5 s.
  - Trade hooks support several listeners.
  - Stream stale and recovered events commit on their own.
  To change: the webhook cursor advances before sending, so it is at-most-once and a crash can lose an alert. The lead decides at-least-once (advance after a successful send; a rare duplicate is better than a lost risk-stop alert). This comes after the tester.
- Tester started.
- Tester (24 tests): passed
  - exactly-once feed events across a crash;
  - credential, path and scheme protection for the webhook;
  - a 200-event flood (4 posts, all delivered);
  - two SSE clients.
  Failed or found:
  - a 1,000-event burst went out as one 623 KB post;
  - at-most-once delivery was confirmed;
  - `price_above` created above the price fired at once;
  - `get_events` was too large for the LLM (30 lines, 6 KB);
  - MCP accepted a negative `since_id`;
  - SSE resumed past pruned events silently.
- Fix round 1 (lead decisions):
  - at-least-once, cursor-driven webhook delivery that resumes after a restart;
  - batches of at most 50 events and 60 KB;
  - price alerts only on a cross (rejected with a hint when already beyond);
  - `get_events` defaults to 20 lines, cuts lines at 140 characters and the text at 4,000;
  - a negative `since_id` is refused;
  - an SSE `gap` frame after pruning.
  The tester's assertions were updated only where these decisions change them. The lead made the newest-event SSE test deterministic: it waits for a keep-alive instead of a fixed 0.1 s sleep, which raced. 1,120 tests pass. Done.

## Result

**Finished:** 2026-12-08.

**How to test it:**

```
uv run pytest backend/tests/application/test_f17_feed.py backend/tests/application/test_f17_alerts.py backend/tests/application/test_f17_tester.py backend/tests/adapters/test_f17_store.py backend/tests/adapters/test_f17_mcp.py backend/tests/adapters/rest/test_f17_rest.py backend/tests/adapters/rest/test_f17_tester_rest.py
```

**How it was tested:**

- 48 builder tests and 24 tester tests.
- Feed: each producer (paper fills and cancels, live start, fill, risk stop and failure, gap, `matching_paused`, stale and recovered streams) writes its event once, in commit order. A rolled-back change leaves no event, including after a crash during a risk stop. Paging by `since_id` under concurrent writes has no gaps or repeats.
- Price alerts: they fire strictly beyond the level, once or repeated with a cooldown, also on the 24-hour change. The 51st is refused; a level already crossed is refused with a hint.
- Webhook, against a real local HTTP server:
  - `text` and `content` fields;
  - only notifying kinds are sent;
  - 3 tries, then `webhook_failed` (not posted);
  - at most 1 post per second, with batches of at most 50 events and 60 KB;
  - a 1,000-event burst is fully delivered;
  - at-least-once across a crash;
  - a hanging server never blocks trading;
  - credentials and non-http schemes are refused, and only the host is ever shown;
  - only the person can set it.
- SSE: live push to two clients, resume with `Last-Event-ID`, a `gap` frame after pruning, keep-alives, and foreign Origin or Host refused.
- Retention prunes and keeps ids increasing.
- 1,120 tests pass; ruff and pyright are clean. 22 MCP tools.

**Known limits and notes:**

- At-least-once means a rare duplicate webhook after a crash.
- SSE polls the feed every 0.5 s.
- Browser notifications come with the web app (F19).
- Alerts on the same millisecond fire in id order.
