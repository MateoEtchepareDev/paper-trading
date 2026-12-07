import pytest

from pt_protocol.address import InvalidAddress, TcpAddress, UnixAddress, parse_address


def test_parses_unix_address() -> None:
    assert parse_address("unix:/run/pt/sandbox.sock") == UnixAddress("/run/pt/sandbox.sock")


def test_parses_tcp_address() -> None:
    assert parse_address("tcp:127.0.0.1:8711") == TcpAddress("127.0.0.1", 8711)


@pytest.mark.parametrize(
    "text",
    ["", "unix:", "tcp:127.0.0.1", "tcp::8711", "tcp:host:notaport", "tcp:host:70000", "http:x:1"],
)
def test_rejects_invalid_address(text: str) -> None:
    with pytest.raises(InvalidAddress):
        parse_address(text)
