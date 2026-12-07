"""Parse sandbox addresses: "unix:/path" or "tcp:host:port"."""

from dataclasses import dataclass


class InvalidAddress(ValueError):
    """The address text is not "unix:<path>" or "tcp:<host>:<port>"."""


@dataclass(frozen=True)
class UnixAddress:
    path: str


@dataclass(frozen=True)
class TcpAddress:
    host: str
    port: int


type Address = UnixAddress | TcpAddress


def parse_address(text: str) -> Address:
    scheme, sep, rest = text.partition(":")
    if not sep or not rest:
        raise InvalidAddress(text)
    if scheme == "unix":
        return UnixAddress(rest)
    if scheme == "tcp":
        return _parse_tcp(text, rest)
    raise InvalidAddress(text)


def _parse_tcp(text: str, rest: str) -> TcpAddress:
    host, sep, port_text = rest.rpartition(":")
    if not sep or not host:
        raise InvalidAddress(text)
    try:
        port = int(port_text)
    except ValueError:
        raise InvalidAddress(text) from None
    if not 0 <= port <= 65535:
        raise InvalidAddress(text)
    return TcpAddress(host, port)
