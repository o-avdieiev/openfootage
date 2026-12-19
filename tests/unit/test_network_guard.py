"""The autouse network guard in ``tests/conftest.py`` blocks the internet but allows loopback."""

import asyncio
import socket

import pytest

from tests.conftest import NetworkBlockedError


@pytest.mark.parametrize("address", [("93.184.216.34", 443), ("2606:2800:220:1:248:1893:25c8:1946", 443)])
def test_external_connect_is_blocked(address: tuple[str, int]) -> None:
    family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock, pytest.raises(NetworkBlockedError):
        sock.connect(address)


def test_external_connect_ex_is_blocked() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock, pytest.raises(NetworkBlockedError):
        sock.connect_ex(("93.184.216.34", 80))


def test_external_dns_and_create_connection_are_blocked() -> None:
    with pytest.raises(NetworkBlockedError):
        socket.getaddrinfo("example.com", 443)
    with pytest.raises(NetworkBlockedError):
        socket.create_connection(("example.com", 443))


def test_loopback_connect_is_allowed() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        with socket.create_connection(server.getsockname(), timeout=5) as client:
            conn, _ = server.accept()
            with conn:
                client.sendall(b"ping")
                assert conn.recv(4) == b"ping"


def test_localhost_resolution_is_allowed() -> None:
    assert socket.getaddrinfo("localhost", 80)


def test_socketpair_and_event_loop_work() -> None:
    a, b = socket.socketpair()
    with a, b:
        a.sendall(b"x")
        assert b.recv(1) == b"x"
    loop = asyncio.new_event_loop()
    try:
        assert loop.run_until_complete(asyncio.sleep(0, result=42)) == 42
    finally:
        loop.close()
