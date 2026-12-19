import socket
from collections.abc import Iterator
from typing import NoReturn

import pytest


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class NetworkBlockedError(RuntimeError):
    """A non-live test tried to open a real network connection."""


@pytest.fixture(autouse=True)
def _block_network(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail any non-``live`` test that resolves hosts or connects an inet socket.

    respx and ``httpx.MockTransport`` intercept requests before any socket is opened, so mocked tests are unaffected.
    Unix-domain sockets (used by the event loop internally) stay allowed.
    """
    if request.node.get_closest_marker("live") is not None:
        yield
        return

    def refuse(*args: object, **kwargs: object) -> NoReturn:
        raise NetworkBlockedError(f"real network access in a unit test: {args!r}")

    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def guarded_connect(self: socket.socket, address: object) -> None:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            refuse(address)
        real_connect(self, address)  # type: ignore[arg-type]  # address shape depends on the socket family

    def guarded_connect_ex(self: socket.socket, address: object) -> int:
        if self.family in (socket.AF_INET, socket.AF_INET6):
            refuse(address)
        return real_connect_ex(self, address)  # type: ignore[arg-type]  # address shape depends on the socket family

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    yield
