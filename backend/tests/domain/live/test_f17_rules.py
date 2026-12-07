"""F17 pure rules: what the notify rule selects, which fills and cancels become events, and the
price and change alert conditions. No I/O."""

from decimal import Decimal as D

import pytest

from papertrading.domain.errors import DomainError
from papertrading.domain.live.events import (
    DEFAULT_RULE,
    AlertCondition,
    AlertMode,
    NotifyRule,
    PriceAlert,
    Severity,
    change_alert_fires,
    check_alert_fields,
    cooldown_passed,
    notifies,
    price_alert_fires,
    status_drafts,
)
from papertrading.domain.models import Order, OrderSource, OrderStatus, OrderType, Side


def _alert(condition: AlertCondition, value: str, last: int | None = None) -> PriceAlert:
    return PriceAlert(
        "A-00000001", "BTCUSDT", condition, D(value), AlertMode.REPEAT, 60_000, 0, last
    )


def test_default_rule_pushes_risk_stops_failures_gaps_alerts_and_live_fills_only() -> None:
    assert notifies(DEFAULT_RULE, "risk_stop", "warning", "L-1")
    assert notifies(DEFAULT_RULE, "run_failed", "critical", "L-1")
    assert notifies(DEFAULT_RULE, "order_filled", "info", "L-1")
    assert notifies(DEFAULT_RULE, "price_alert", "info", "A-1")
    assert not notifies(DEFAULT_RULE, "order_filled", "info", "paper")
    assert not notifies(DEFAULT_RULE, "run_started", "info", "L-1")
    assert not notifies(DEFAULT_RULE, "webhook_failed", "warning", "system")


def test_minimum_severity_is_applied_after_the_kind() -> None:
    rule = NotifyRule(frozenset({"run_started", "risk_stop"}), Severity.WARNING)
    assert notifies(rule, "risk_stop", "warning", "L-1")
    assert not notifies(rule, "run_started", "info", "L-1")


def test_a_cancel_is_one_event_and_only_when_the_status_changes() -> None:
    canceled = _order(7, OrderStatus.CANCELED)
    assert [d.kind for d in status_drafts(1, "paper", {7: OrderStatus.NEW}, [canceled])] == [
        "order_canceled"
    ]
    assert status_drafts(1, "paper", {7: OrderStatus.CANCELED}, [canceled]) == []
    open_order = _order(8, OrderStatus.NEW)
    assert status_drafts(1, "paper", {}, [open_order]) == []


def test_price_alert_fires_strictly_beyond_the_level() -> None:
    above = _alert(AlertCondition.PRICE_ABOVE, "100")
    assert not price_alert_fires(above, D("100"))
    assert price_alert_fires(above, D("100.01"))
    below = _alert(AlertCondition.PRICE_BELOW, "100")
    assert not price_alert_fires(below, D("100"))
    assert price_alert_fires(below, D("99.99"))


def test_change_alerts_fire_on_the_24h_change_and_cooldown_is_respected() -> None:
    up = _alert(AlertCondition.CHANGE_UP_PCT, "5")
    assert change_alert_fires(up, D("5"))
    assert not change_alert_fires(up, D("4.9"))
    down = _alert(AlertCondition.CHANGE_DOWN_PCT, "5")
    assert change_alert_fires(down, D("-5"))
    assert not change_alert_fires(down, D("-4"))
    assert cooldown_passed(_alert(AlertCondition.PRICE_ABOVE, "1"), 10)
    fired = _alert(AlertCondition.PRICE_ABOVE, "1", last=1_000)
    assert not cooldown_passed(fired, 1_000 + 59_999)
    assert cooldown_passed(fired, 1_000 + 60_000)


def test_alert_fields_are_checked_with_hints() -> None:
    cond, mode, cooldown = check_alert_fields("price_below", D("5"), "repeat", None)
    assert (cond, mode, cooldown) == (AlertCondition.PRICE_BELOW, AlertMode.REPEAT, 3_600_000)
    for args in [
        ("price_above", D("0"), "once", None),
        ("price_above", D("5"), "later", None),
        ("price_above", D("5"), "repeat", 0),
        ("change_up_pct", D("1001"), "once", None),
        ("pump", D("5"), "once", None),
    ]:
        with pytest.raises(DomainError) as error:
            check_alert_fields(*args)  # type: ignore[arg-type]
        assert error.value.info.hint


def _order(order_id: int, status: OrderStatus) -> Order:
    return Order(
        order_id=order_id,
        client_order_id="c",
        symbol="BTCUSDT",
        side=Side.BUY,
        type=OrderType.LIMIT,
        time_in_force=None,
        orig_qty=D("1"),
        orig_quote_order_qty=None,
        price=D("50"),
        stop_price=None,
        trailing_delta=None,
        status=status,
        executed_qty=D("0"),
        cummulative_quote_qty=D("0"),
        time=1,
        update_time=1,
        source=OrderSource.MANUAL,
        source_id=None,
        order_list_id=-1,
    )
