"""Agent sessions on disk (F31): the session row, its orders and fills, equity, events, the
wallet's ledger rows, the feed, and the decision journal. Every save is one transaction, and a
save made inside an open transaction joins it (so a start reserves funds and writes its row
together)."""

import json
from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from decimal import Decimal
from typing import Any

from papertrading.adapters.outbound.storage.database import Database
from papertrading.adapters.outbound.storage.event_store import insert_feed
from papertrading.adapters.outbound.storage.live_store import fill_json, order_json
from papertrading.adapters.outbound.storage.trading_store import fill_from, order_from
from papertrading.application.ports import (
    AccountEventRow,
    AgentChange,
    AgentConfig,
    AgentRecord,
    AgentState,
    DecisionRecord,
    LedgerRow,
)
from papertrading.domain.agent.evaluation import MISSING_BITS, Outcome
from papertrading.domain.agent.journal import NON_DECISIONS
from papertrading.domain.agent.limits import Allowed, Limits, ParamRange, SupervisorLimits
from papertrading.domain.agent.session import KIND_TRADE
from papertrading.domain.engine.step import EquityPoint
from papertrading.domain.exchange.account import AccountState
from papertrading.domain.exchange.book_matcher import MatcherState, TrailState
from papertrading.domain.models import Fill, Order

MAX_AGENTS_KEY = "max_agents"
_LIVE = ("running", "paused")
_ACTIVE = ("starting", "running", "paused")
_FINISHED = ("stopped", "failed")


def _dec(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _flag(value: bool | None) -> int | None:
    return None if value is None else int(value)


def _missing_bits(names: frozenset[str]) -> int:
    return sum(MISSING_BITS[name] for name in names)


def _missing_names(bits: int) -> frozenset[str]:
    return frozenset(name for name, bit in MISSING_BITS.items() if bits & bit)


def _is_flag(value: int | None) -> bool | None:
    return None if value is None else bool(value)


def _limits_json(limits: Limits) -> dict[str, Any]:
    return {
        "order_types": sorted(limits.order_types),
        "max_position_pct": str(limits.max_position_pct),
        "max_order_pct": str(limits.max_order_pct),
        "orders_per_hour": limits.orders_per_hour,
        "min_gap_s": limits.min_gap_s,
        "max_open_orders": limits.max_open_orders,
        "price_band_pct": str(limits.price_band_pct),
        "daily_loss_pct": str(limits.daily_loss_pct),
        "total_loss_pct": str(limits.total_loss_pct),
        "limit_hits": limits.limit_hits,
    }


def _limits_from(raw: Mapping[str, Any]) -> Limits:
    return Limits(
        order_types=frozenset(raw["order_types"]),
        max_position_pct=Decimal(raw["max_position_pct"]),
        max_order_pct=Decimal(raw["max_order_pct"]),
        orders_per_hour=int(raw["orders_per_hour"]),
        min_gap_s=int(raw["min_gap_s"]),
        max_open_orders=int(raw["max_open_orders"]),
        price_band_pct=Decimal(raw["price_band_pct"]),
        daily_loss_pct=Decimal(raw["daily_loss_pct"]),
        total_loss_pct=Decimal(raw["total_loss_pct"]),
        limit_hits=int(raw["limit_hits"]),
    )


def _config_json(config: AgentConfig) -> str:
    return json.dumps(
        {
            "agent_id": config.agent_id,
            "created": config.created,
            "symbols": list(config.symbols),
            "quote_asset": config.quote_asset,
            "timeframe": config.timeframe,
            "budget": str(config.budget),
            "start_value": str(config.start_value),
            "instructions": config.instructions,
            "limits": _limits_json(config.limits),
            "take_profit_pct": _text(config.take_profit_pct),
            "stop_below": {s: str(v) for s, v in config.stop_below.items()},
            "stop_above": {s: str(v) for s, v in config.stop_above.items()},
            "silent_pause": config.silent_pause,
            "driver": config.driver,
            "wake_timeout_s": config.wake_timeout_s,
            "call_cap": config.call_cap,
            "token_cap": config.token_cap,
            "kind": config.kind,
            "allowed": [_allowed_json(a) for a in config.allowed],
            "supervisor": config.supervisor.describe(),
            "rebalance": None if config.rebalance is None else dict(config.rebalance),
            "market": config.market,
        }
    )


def _allowed_json(entry: Allowed) -> dict[str, Any]:
    return {
        "name": entry.name,
        "version": entry.version,
        "ranges": {
            name: {
                "low": _text(rng.low),
                "high": _text(rng.high),
                "choices": list(rng.choices),
            }
            for name, rng in entry.ranges.items()
        },
        "summary": dict(entry.summary),
    }


def _allowed_from(raw: Mapping[str, Any]) -> Allowed:
    ranges = {
        name: ParamRange(
            low=_dec(rng["low"]),
            high=_dec(rng["high"]),
            choices=tuple(str(c) for c in rng["choices"]),
        )
        for name, rng in raw["ranges"].items()
    }
    return Allowed(
        name=str(raw["name"]),
        version=int(raw["version"]),
        ranges=ranges,
        summary={str(k): str(v) for k, v in raw["summary"].items()},
    )


def _supervisor_from(raw: Mapping[str, Any] | None) -> SupervisorLimits:
    if raw is None:
        return SupervisorLimits()
    return SupervisorLimits(
        min_run_hours=int(raw["min_run_hours"]),
        max_starts_per_day=int(raw["max_starts_per_day"]),
        max_children=int(raw["max_children"]),
    )


def _config_from(raw: Mapping[str, Any]) -> AgentConfig:
    return AgentConfig(
        agent_id=str(raw["agent_id"]),
        created=int(raw["created"]),
        symbols=tuple(raw["symbols"]),
        quote_asset=str(raw["quote_asset"]),
        timeframe=str(raw["timeframe"]),
        budget=Decimal(raw["budget"]),
        start_value=Decimal(raw["start_value"]),
        instructions=raw["instructions"],
        limits=_limits_from(raw["limits"]),
        take_profit_pct=_dec(raw["take_profit_pct"]),
        stop_below={s: Decimal(v) for s, v in raw["stop_below"].items()},
        stop_above={s: Decimal(v) for s, v in raw["stop_above"].items()},
        silent_pause=bool(raw["silent_pause"]),
        driver=str(raw["driver"]),
        wake_timeout_s=int(raw.get("wake_timeout_s", 180)),
        call_cap=int(raw.get("call_cap", 100)),
        token_cap=int(raw.get("token_cap", 1_500_000)),
        kind=str(raw.get("kind", KIND_TRADE)),
        allowed=tuple(_allowed_from(a) for a in raw.get("allowed", [])),
        supervisor=_supervisor_from(raw.get("supervisor")),
        rebalance=raw.get("rebalance"),
        market=str(raw.get("market", "spot")),
    )


def _state_json(state: AgentState) -> str:
    account = state.account
    matcher = state.matcher
    return json.dumps(
        {
            "status": state.status,
            "pause_reason": state.pause_reason,
            "stop_reason": state.stop_reason,
            "ended": state.ended,
            "last_candle": state.last_candle,
            "wakes": state.wakes,
            "pending": state.pending,
            "unanswered": state.unanswered,
            "wake_time": state.wake_time,
            "prev_wake": state.prev_wake,
            "day_start": state.day_start,
            "day_equity": str(state.day_equity),
            "resume_at": state.resume_at,
            "open_refusals": [dict(r) for r in state.open_refusals],
            "recent_refusals": list(state.recent_refusals),
            "cancelled": list(state.cancelled),
            "decision_mark": state.decision_mark,
            "briefing": None if state.briefing is None else dict(state.briefing),
            "prices": {s: str(p) for s, p in state.prices.items()},
            "wallet": {a: [str(f), str(lk)] for a, (f, lk) in state.wallet.items()},
            "order_locks": {str(i): [a, str(v)] for i, (a, v) in account.order_locks.items()},
            "list_locks": {str(i): [a, str(v)] for i, (a, v) in account.list_locks.items()},
            "leg_allot": {str(i): str(v) for i, v in account.leg_allot.items()},
            "next_order_id": account.next_order_id,
            "next_trade_id": account.next_trade_id,
            "next_list_id": account.next_list_id,
            "triggered": sorted(matcher.triggered),
            "trails": {
                str(i): [t.active, str(t.extreme), str(t.ref)] for i, t in matcher.trails.items()
            },
            "crossed": {
                str(i): {str(p): str(q) for p, q in levels.items()}
                for i, levels in matcher.crossed.items()
            },
            "thinking": state.thinking,
            "children": list(state.children),
        }
    )


def _state_from(raw: Mapping[str, Any], orders: list[Order], fills: list[Fill]) -> AgentState:
    account = AccountState(
        orders=orders,
        fills=fills,
        order_locks={int(i): (str(v[0]), Decimal(v[1])) for i, v in raw["order_locks"].items()},
        list_locks={int(i): (str(v[0]), Decimal(v[1])) for i, v in raw["list_locks"].items()},
        leg_allot={int(i): Decimal(v) for i, v in raw["leg_allot"].items()},
        next_order_id=int(raw["next_order_id"]),
        next_trade_id=int(raw["next_trade_id"]),
        next_list_id=int(raw["next_list_id"]),
    )
    matcher = MatcherState(
        triggered=frozenset(int(i) for i in raw["triggered"]),
        trails={
            int(i): TrailState(bool(v[0]), Decimal(v[1]), Decimal(v[2]))
            for i, v in raw["trails"].items()
        },
        crossed={
            int(i): {Decimal(p): Decimal(q) for p, q in levels.items()}
            for i, levels in raw["crossed"].items()
        },
    )
    briefing = raw["briefing"]
    return AgentState(
        status=str(raw["status"]),
        pause_reason=raw["pause_reason"],
        stop_reason=raw["stop_reason"],
        ended=raw["ended"],
        last_candle=raw["last_candle"],
        wakes=int(raw["wakes"]),
        pending=raw["pending"],
        unanswered=int(raw["unanswered"]),
        wake_time=raw["wake_time"],
        prev_wake=raw["prev_wake"],
        day_start=int(raw["day_start"]),
        day_equity=Decimal(raw["day_equity"]),
        resume_at=raw["resume_at"],
        open_refusals=tuple(dict(r) for r in raw["open_refusals"]),
        recent_refusals=tuple(int(t) for t in raw["recent_refusals"]),
        cancelled=tuple(int(i) for i in raw["cancelled"]),
        decision_mark=int(raw["decision_mark"]),
        briefing=None if briefing is None else dict(briefing),
        prices={s: Decimal(p) for s, p in raw["prices"].items()},
        wallet={a: (Decimal(v[0]), Decimal(v[1])) for a, v in raw["wallet"].items()},
        account=account,
        matcher=matcher,
        thinking=raw.get("thinking"),
        children=tuple(str(c) for c in raw.get("children", [])),
    )


def _decision_row(decision: DecisionRecord, agent_id: str) -> tuple[Any, ...]:
    return (
        agent_id,
        decision.time,
        decision.trigger,
        decision.action,
        decision.reasoning,
        _text(decision.confidence),
        decision.next_check,
        decision.model,
        decision.driver,
        json.dumps(list(decision.orders_placed)),
        json.dumps(list(decision.orders_cancelled)),
        json.dumps([dict(r) for r in decision.refusals]),
        decision.tokens_in,
        decision.tokens_out,
        decision.latency_ms,
        decision.briefing_hash,
        decision.briefing_text,
        decision.model_calls,
        decision.tool_calls,
        json.dumps(list(decision.children)),
        int(decision.action in NON_DECISIONS),
    )


def _decision_from(row: Any) -> DecisionRecord:
    return DecisionRecord(
        time=int(row["time"]),
        trigger=str(row["trigger"]),
        action=str(row["action"]),
        reasoning=str(row["reasoning"]),
        driver=str(row["driver"]),
        confidence=_dec(row["confidence"]),
        next_check=row["next_check"],
        model=row["model"],
        orders_placed=tuple(int(i) for i in json.loads(row["orders_placed"])),
        orders_cancelled=tuple(int(i) for i in json.loads(row["orders_cancelled"])),
        refusals=tuple(dict(r) for r in json.loads(row["refusals"])),
        tokens_in=row["tokens_in"],
        tokens_out=row["tokens_out"],
        briefing_hash=row["briefing_hash"],
        briefing_text=row["briefing_text"],
        decision_id=int(row["decision_id"]),
        latency_ms=row["latency_ms"],
        model_calls=int(row["model_calls"]),
        tool_calls=row["tool_calls"],
        children=tuple(str(c) for c in json.loads(row["children"])),
        outcome=Outcome(
            pnl=_dec(row["pnl"]),
            move_1h=_dec(row["move_1h"]),
            move_4h=_dec(row["move_4h"]),
            direction=row["direction"],
            hit_1h=_is_flag(row["hit_1h"]),
            hit_4h=_is_flag(row["hit_4h"]),
            final=bool(row["outcome_final"]),
            missing=_missing_names(int(row["outcome_missing"])),
        ),
    )


def _ledger_values(row: LedgerRow) -> tuple[Any, ...]:
    return (
        row.time,
        row.wallet,
        row.kind,
        row.asset,
        str(row.free_delta),
        str(row.locked_delta),
        row.order_id,
        row.trade_id,
        row.note,
    )


class SqliteAgentStore:
    def __init__(self, db: Database) -> None:
        self._db = db

    def create(self, config: AgentConfig, change: AgentChange) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO agent_sessions (agent_id, created, status, config, state, kind) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    config.agent_id,
                    config.created,
                    change.state.status,
                    _config_json(config),
                    _state_json(change.state),
                    config.kind,
                ),
            )
            self._write(conn, change)

    def commit(self, change: AgentChange) -> None:
        with self._db.transaction() as conn:
            if change.config is None:
                conn.execute(
                    "UPDATE agent_sessions SET status = ?, state = ? WHERE agent_id = ?",
                    (change.state.status, _state_json(change.state), change.agent_id),
                )
            else:
                conn.execute(
                    "UPDATE agent_sessions SET status = ?, state = ?, config = ? "
                    "WHERE agent_id = ?",
                    (
                        change.state.status,
                        _state_json(change.state),
                        _config_json(change.config),
                        change.agent_id,
                    ),
                )
            self._write(conn, change)

    def load(self, agent_id: str) -> AgentRecord | None:
        rows = self._db.query("SELECT * FROM agent_sessions WHERE agent_id = ?", (agent_id,))
        return self._record(rows[0]) if rows else None

    def live(self) -> list[AgentRecord]:
        return self._by_status(_LIVE, "created, agent_id")

    def starting(self) -> list[AgentRecord]:
        return self._by_status(("starting",), "created, agent_id")

    def finished_with_funds(self) -> list[AgentRecord]:
        return self._by_status(_FINISHED, "created, agent_id")

    def unit(self) -> AbstractContextManager[Any]:
        return self._db.transaction()

    def recent(self, limit: int) -> list[AgentRecord]:
        rows = self._db.query(
            "SELECT * FROM agent_sessions ORDER BY created DESC, agent_id DESC LIMIT ?", (limit,)
        )
        return [self._record(r) for r in rows]

    def count_active(self) -> int:
        marks = ", ".join("?" for _ in _ACTIVE)
        rows = self._db.query(
            f"SELECT COUNT(*) AS n FROM agent_sessions WHERE status IN ({marks})", _ACTIVE
        )
        return int(rows[0]["n"])

    def equity(self, agent_id: str) -> list[EquityPoint]:
        rows = self._db.query(
            "SELECT time, equity FROM agent_equity WHERE agent_id = ? ORDER BY time", (agent_id,)
        )
        return [EquityPoint(int(r["time"]), Decimal(r["equity"])) for r in rows]

    def events(self, agent_id: str) -> list[AccountEventRow]:
        rows = self._db.query(
            "SELECT event_id, time, kind, detail FROM agent_events WHERE agent_id = ? "
            "ORDER BY event_id",
            (agent_id,),
        )
        return [
            AccountEventRow(int(r["time"]), str(r["kind"]), str(r["detail"]), int(r["event_id"]))
            for r in rows
        ]

    def decisions(self, agent_id: str, limit: int, offset: int) -> list[DecisionRecord]:
        rows = self._db.query(
            "SELECT * FROM agent_decisions WHERE agent_id = ? "
            "ORDER BY decision_id DESC LIMIT ? OFFSET ?",
            (agent_id, limit, offset),
        )
        return [_decision_from(r) for r in rows]

    def all_decisions(self, agent_id: str) -> list[DecisionRecord]:
        rows = self._db.query(
            "SELECT * FROM agent_decisions WHERE agent_id = ? ORDER BY decision_id", (agent_id,)
        )
        return [_decision_from(r) for r in rows]

    def pending_outcomes(self) -> list[str]:
        rows = self._db.query(
            "SELECT d.agent_id AS agent_id FROM agent_decisions d "
            "JOIN agent_sessions s ON s.agent_id = d.agent_id "
            "WHERE d.outcome_final = 0 GROUP BY d.agent_id ORDER BY MIN(s.created), d.agent_id"
        )
        return [str(r["agent_id"]) for r in rows]

    def set_outcomes(self, agent_id: str, outcomes: Sequence[tuple[int, Outcome]]) -> None:
        with self._db.transaction() as conn:
            conn.executemany(
                "UPDATE agent_decisions SET pnl = ?, move_1h = ?, move_4h = ?, direction = ?, "
                "hit_1h = ?, hit_4h = ?, outcome_final = ?, outcome_missing = ? "
                "WHERE agent_id = ? AND decision_id = ?",
                [
                    (
                        _text(o.pnl),
                        _text(o.move_1h),
                        _text(o.move_4h),
                        o.direction,
                        _flag(o.hit_1h),
                        _flag(o.hit_4h),
                        int(o.final),
                        _missing_bits(o.missing),
                        agent_id,
                        decision_id,
                    )
                    for decision_id, o in outcomes
                ],
            )

    def builtin_usage(self, since: int, agent_id: str | None) -> tuple[int, int]:
        sql = (
            "SELECT COALESCE(SUM(model_calls), 0) AS calls, "
            "COALESCE(SUM(COALESCE(tokens_in, 0) + COALESCE(tokens_out, 0)), 0) AS tokens "
            "FROM agent_decisions WHERE driver = 'builtin' AND time >= ?"
        )
        params: tuple[Any, ...] = (since,)
        if agent_id is not None:
            sql += " AND agent_id = ?"
            params = (since, agent_id)
        row = self._db.query(sql, params)[0]
        return int(row["calls"]), int(row["tokens"])

    def get_max_agents(self) -> int | None:
        rows = self._db.query("SELECT value FROM trading_meta WHERE key = ?", (MAX_AGENTS_KEY,))
        return int(rows[0]["value"]) if rows else None

    def set_max_agents(self, value: int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO trading_meta (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (MAX_AGENTS_KEY, str(value)),
            )

    def add_token(self, token_hash: str, agent_id: str, now: int) -> None:
        with self._db.transaction() as conn:
            conn.execute(
                "INSERT INTO agent_tokens (token_hash, agent_id, created) VALUES (?, ?, ?)",
                (token_hash, agent_id, now),
            )

    def revoke_tokens(self, agent_id: str, now: int) -> int:
        with self._db.transaction() as conn:
            cursor = conn.execute(
                "UPDATE agent_tokens SET revoked = ? WHERE agent_id = ? AND revoked IS NULL",
                (now, agent_id),
            )
            return cursor.rowcount

    def token_agent(self, token_hash: str) -> str | None:
        """The session a live token belongs to: not revoked, and the session still running."""
        placeholders = ", ".join("?" for _ in _ACTIVE)
        rows = self._db.query(
            "SELECT t.agent_id FROM agent_tokens t "
            "JOIN agent_sessions s ON s.agent_id = t.agent_id "
            f"WHERE t.token_hash = ? AND t.revoked IS NULL AND s.status IN ({placeholders})",
            (token_hash, *_ACTIVE),
        )
        return str(rows[0]["agent_id"]) if rows else None

    def _by_status(self, statuses: tuple[str, ...], order: str) -> list[AgentRecord]:
        marks = ", ".join("?" for _ in statuses)
        rows = self._db.query(
            f"SELECT * FROM agent_sessions WHERE status IN ({marks}) ORDER BY {order}", statuses
        )
        return [self._record(r) for r in rows]

    def _record(self, row: Any) -> AgentRecord:
        agent_id = str(row["agent_id"])
        orders = [
            order_from(json.loads(r["body"]))
            for r in self._db.query(
                "SELECT body FROM agent_orders WHERE agent_id = ? ORDER BY order_id", (agent_id,)
            )
        ]
        fills = [
            fill_from(json.loads(r["body"]))
            for r in self._db.query(
                "SELECT body FROM agent_fills WHERE agent_id = ? ORDER BY trade_id", (agent_id,)
            )
        ]
        config = _config_from(json.loads(row["config"]))
        state = _state_from(json.loads(row["state"]), orders, fills)
        return AgentRecord(config, state)

    def _write(self, conn: Any, change: AgentChange) -> None:
        agent_id = change.agent_id
        account = change.state.account
        triggered = change.state.matcher.triggered
        conn.executemany(
            "INSERT INTO agent_orders (agent_id, order_id, body) VALUES (?, ?, ?) "
            "ON CONFLICT (agent_id, order_id) DO UPDATE SET body = excluded.body",
            [(agent_id, o.order_id, order_json(o, account, triggered)) for o in change.orders],
        )
        conn.executemany(
            "INSERT OR IGNORE INTO agent_fills (agent_id, trade_id, body) VALUES (?, ?, ?)",
            [(agent_id, f.trade_id, fill_json(f)) for f in change.fills],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO agent_equity (agent_id, time, equity) VALUES (?, ?, ?)",
            [(agent_id, p.time, str(p.equity)) for p in change.equity],
        )
        conn.executemany(
            "INSERT INTO agent_events (agent_id, time, kind, detail) VALUES (?, ?, ?, ?)",
            [(agent_id, e.time, e.kind, e.detail) for e in change.events],
        )
        conn.executemany(
            "INSERT INTO ledger (time, wallet, kind, asset, free_delta, locked_delta, "
            "order_id, trade_id, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [_ledger_values(row) for row in change.ledger],
        )
        conn.executemany(
            "INSERT INTO agent_decisions (agent_id, time, trigger, action, reasoning, confidence, "
            "next_check, model, driver, orders_placed, orders_cancelled, refusals, tokens_in, "
            "tokens_out, latency_ms, briefing_hash, briefing_text, model_calls, tool_calls, "
            "children, outcome_final) VALUES "
            "(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [_decision_row(d, agent_id) for d in change.decisions],
        )
        insert_feed(conn, change.feed)
