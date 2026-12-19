import random

import httpx
import pytest
import respx

from openfootage.config import Settings
from openfootage.errors import ErrorCode, ProviderError
from openfootage.http import HttpClient, Politeness, create_client, host_allowed

POLITE = Politeness(max_concurrency=1, min_interval_s=0.0, timeout_s=5.0)
SUFFIXES = ("archive.org",)


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://archive.org/download/x/y.mp4", True),
        ("https://dn1.us.archive.org/0/items/x/y.mp4", True),
        ("https://ARCHIVE.org/x", True),
        ("https://evil-archive.org/x", False),
        ("https://archive.org.evil.example/x", False),
        ("http://archive.org/download/x", False),
        ("ftp://archive.org/x", False),
        ("https://example.org/x", False),
    ],
)
def test_host_allowed_suffix_rules(url: str, allowed: bool) -> None:
    assert host_allowed(httpx.URL(url), SUFFIXES) is allowed


def _http() -> HttpClient:
    return HttpClient(create_client(Settings()), rng=random.Random(0))


async def test_stream_download_follows_allowed_redirect(respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://archive.org/download/x/y.mp4").respond(302, headers={"Location": "https://dn1.us.archive.org/0/items/x/y.mp4"})
    respx_mock.get("https://dn1.us.archive.org/0/items/x/y.mp4").respond(200, content=b"\x00\x00\x00\x18ftypmp42")
    async with _http().stream_download("ia", POLITE, "https://archive.org/download/x/y.mp4", allowed_suffixes=SUFFIXES) as response:
        assert response.status_code == 200
        assert await response.aread() == b"\x00\x00\x00\x18ftypmp42"


async def test_relative_redirect_is_resolved(respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://archive.org/a").respond(301, headers={"Location": "/b"})
    respx_mock.get("https://archive.org/b").respond(200, content=b"ok")
    async with _http().stream_download("ia", POLITE, "https://archive.org/a", allowed_suffixes=SUFFIXES) as response:
        assert await response.aread() == b"ok"


async def test_initial_url_must_be_allowed(respx_mock: respx.MockRouter) -> None:
    with pytest.raises(ProviderError) as exc:
        async with _http().stream_download("ia", POLITE, "https://example.org/x.mp4", allowed_suffixes=SUFFIXES):
            pass  # pragma: no cover - never entered
    assert exc.value.code is ErrorCode.HOST_NOT_ALLOWED


async def test_redirect_to_foreign_host_rejected(respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://archive.org/x").respond(302, headers={"Location": "https://evil-archive.org/x"})
    with pytest.raises(ProviderError) as exc:
        async with _http().stream_download("ia", POLITE, "https://archive.org/x", allowed_suffixes=SUFFIXES):
            pass  # pragma: no cover - never entered
    assert exc.value.code is ErrorCode.HOST_NOT_ALLOWED
    assert "evil-archive.org" in exc.value.model_message()


async def test_redirect_to_http_rejected(respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://archive.org/x").respond(302, headers={"Location": "http://archive.org/x"})
    with pytest.raises(ProviderError) as exc:
        async with _http().stream_download("ia", POLITE, "https://archive.org/x", allowed_suffixes=SUFFIXES):
            pass  # pragma: no cover - never entered
    assert exc.value.code is ErrorCode.HOST_NOT_ALLOWED


async def test_redirect_limit(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get("https://archive.org/loop").respond(302, headers={"Location": "https://archive.org/loop"})
    with pytest.raises(ProviderError) as exc:
        async with _http().stream_download("ia", POLITE, "https://archive.org/loop", allowed_suffixes=SUFFIXES, max_redirects=3):
            pass  # pragma: no cover - never entered
    assert exc.value.code is ErrorCode.DOWNLOAD_FAILED
    assert route.call_count == 4


async def test_redirect_without_location_fails(respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://archive.org/x").respond(302)
    with pytest.raises(ProviderError) as exc:
        async with _http().stream_download("ia", POLITE, "https://archive.org/x", allowed_suffixes=SUFFIXES):
            pass  # pragma: no cover - never entered
    assert exc.value.code is ErrorCode.DOWNLOAD_FAILED


async def test_download_http_error_status(respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://archive.org/x").respond(403)
    with pytest.raises(ProviderError) as exc:
        async with _http().stream_download("ia", POLITE, "https://archive.org/x", allowed_suffixes=SUFFIXES):
            pass  # pragma: no cover - never entered
    assert exc.value.code is ErrorCode.DOWNLOAD_FAILED
    assert "403" in exc.value.model_message()


async def test_download_connect_error_is_download_failed(respx_mock: respx.MockRouter) -> None:
    respx_mock.get("https://archive.org/x").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(ProviderError) as exc:
        async with _http().stream_download("ia", POLITE, "https://archive.org/x", allowed_suffixes=SUFFIXES):
            pass  # pragma: no cover - never entered
    assert exc.value.code is ErrorCode.DOWNLOAD_FAILED
