import ipaddress
import socket
from collections.abc import Iterator
from typing import NoReturn

import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class NetworkBlockedError(RuntimeError):
    """A non-live test tried to open a real network connection."""


_LOCAL_HOSTNAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"})


def _is_local_host(host: object) -> bool:
    """True for loopback addresses (127.0.0.0/8, ::1) and the ``localhost`` names."""
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    name = host.strip("[]").split("%", 1)[0].rstrip(".").lower()
    if name in _LOCAL_HOSTNAMES or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def _is_local_address(address: object) -> bool:
    return isinstance(address, tuple) and len(address) >= 2 and _is_local_host(address[0])


@pytest.fixture(autouse=True)
def _block_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail any non-``live`` test that resolves or connects to a non-local host.

    respx and ``httpx.MockTransport`` intercept requests before any socket is opened, so mocked tests are unaffected.
    Loopback (127.0.0.0/8, ::1, ``localhost``) and Unix-domain sockets stay allowed: event loops use them internally,
    e.g. Windows' ProactorEventLoop builds its self-pipe from a socketpair connected over 127.0.0.1.
    """
    if request.node.get_closest_marker("live") is not None:
        yield
        return

    def refuse(*args: object, **kwargs: object) -> NoReturn:
        raise NetworkBlockedError(f"real network access in a unit test: {args!r}")

    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex
    real_getaddrinfo = socket.getaddrinfo
    real_create_connection = socket.create_connection

    def is_blocked(sock: socket.socket, address: object) -> bool:
        return sock.family in (socket.AF_INET, socket.AF_INET6) and not _is_local_address(address)

    def guarded_connect(self: socket.socket, address: object) -> None:
        if is_blocked(self, address):
            refuse(address)
        real_connect(self, address)  # type: ignore[arg-type]  # address shape depends on the socket family

    def guarded_connect_ex(self: socket.socket, address: object) -> int:
        if is_blocked(self, address):
            refuse(address)
        return real_connect_ex(self, address)  # type: ignore[arg-type]  # address shape depends on the socket family

    def guarded_getaddrinfo(host: object, *args: object, **kwargs: object) -> object:
        if host is not None and not _is_local_host(host):
            refuse(host, *args)
        return real_getaddrinfo(host, *args, **kwargs)  # type: ignore[arg-type]  # forwarded unchanged

    def guarded_create_connection(address: object, *args: object, **kwargs: object) -> socket.socket:
        if not _is_local_address(address):
            refuse(address, *args)
        return real_create_connection(address, *args, **kwargs)  # type: ignore[arg-type]  # forwarded unchanged

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", guarded_create_connection)
    yield
