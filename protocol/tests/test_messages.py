from typing import Any

import pytest

from pt_protocol.messages import (
    AnyMessage,
    Candle,
    Close,
    ErrorMessage,
    Load,
    Orders,
    Ready,
    UnknownMessage,
    decode,
)

SAMPLES: list[AnyMessage] = [
    Load("s1", "echo", {"fee": 0.1}),
    Ready("s1"),
    Candle(t=1_700_000_000_000, o=1.0, h=2.0, l=0.5, c=1.5, v=10.0, portfolio={"usdt": 100.0}),
    Orders([{"side": "buy", "type": "market", "size": 1.0}]),
    ErrorMessage("strategy_unknown", "no such strategy", line=3, hint="check the name"),
    ErrorMessage("protocol_order", "expected load"),
    Close(),
]


@pytest.mark.parametrize("message", SAMPLES, ids=lambda m: type(m).__name__)
def test_message_survives_dict_round_trip(message: AnyMessage) -> None:
    data = message.to_dict()

    assert data["type"] == type(message).type
    assert decode(data) == message


def test_candle_coerces_json_numbers_to_float() -> None:
    data: dict[str, Any] = {"type": "candle", "t": 5, "o": 1, "h": 2, "l": 1, "c": 2, "v": 3}
    data["portfolio"] = {}

    candle = decode(data)

    assert isinstance(candle, Candle)
    assert candle.o == 1.0
    assert isinstance(candle.o, float)


def test_unknown_type_raises_unknown_message() -> None:
    with pytest.raises(UnknownMessage, match="bogus"):
        decode({"type": "bogus"})


def test_missing_type_raises_unknown_message() -> None:
    with pytest.raises(UnknownMessage):
        decode({})


def test_missing_field_raises_value_error() -> None:
    with pytest.raises(ValueError, match="session_id"):
        decode({"type": "ready"})


def test_orders_round_trip_preserves_order_dicts() -> None:
    message = Orders([{"side": "sell"}, {"side": "buy"}])

    assert decode(message.to_dict()) == Orders([{"side": "sell"}, {"side": "buy"}])
