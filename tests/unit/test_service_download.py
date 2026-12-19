import json
from collections.abc import Iterable
from importlib.metadata import EntryPoint
from pathlib import Path

import platformdirs
import pytest
import respx

from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, create_client
from openfootage.registry import Registry
from openfootage.service import FootageService
from tests.download_support import MP4_BODY
from tests.providers.fake_provider import API, MEDIA_HOST, FakeProvider

ORIG = f"https://{MEDIA_HOST}/apollo/orig.mp4"
MOBILE = f"https://{MEDIA_HOST}/apollo/mobile.mp4"
VIDEO = {"Content-Type": "video/mp4"}


def no_eps() -> Iterable[EntryPoint]:
    return ()


def make_service(settings: Settings) -> FootageService:
    http = HttpClient(create_client(settings))
    return FootageService(Registry.load(http, settings, builtins=(FakeProvider,), entry_points=no_eps), http, settings)


@pytest.fixture
def details_route(respx_mock: respx.MockRouter) -> respx.Route:
    body = {
        "id": "apollo-11",
        "title": "Apollo 11: Launch",
        "license": "cc-by-4.0",
        "files": [
            {"name": "orig.mp4", "url": ORIG, "height": 1080, "bytes": len(MP4_BODY)},
            {"name": "mobile.mp4", "url": MOBILE, "height": 360, "bytes": 100},
        ],
    }
    return respx_mock.get(f"{API}/items/apollo-11").respond(200, json=body)


async def test_download_best_resolves_concrete_rendition(tmp_path: Path, respx_mock: respx.MockRouter, details_route: respx.Route) -> None:
    media = respx_mock.get(ORIG).respond(200, content=MP4_BODY, headers=VIDEO)
    service = make_service(Settings(download_dir=tmp_path))
    result = await service.download("fake", "apollo-11", "best")
    assert media.call_count == 1
    assert result.rendition == "orig.mp4"
    assert Path(result.path).parent == tmp_path.resolve()
    assert Path(result.path).name.startswith("fake-")
    assert Path(result.path).read_bytes() == MP4_BODY
    sidecar = json.loads(Path(result.sidecar_path).read_text(encoding="utf-8"))
    assert sidecar["clip_id"] == "apollo-11"
    assert sidecar["license"]["id"] == "CC-BY-4.0"


async def test_second_download_transfers_no_media(tmp_path: Path, respx_mock: respx.MockRouter, details_route: respx.Route) -> None:
    media = respx_mock.get(ORIG).respond(200, content=MP4_BODY, headers=VIDEO)
    service = make_service(Settings(download_dir=tmp_path))
    first = await service.download("fake", "apollo-11")
    second = await service.download("fake", "apollo-11")
    assert media.call_count == 1
    assert details_route.called
    assert second.already_present is True
    assert second.path == first.path


async def test_renditions_of_one_clip_do_not_collide(tmp_path: Path, respx_mock: respx.MockRouter, details_route: respx.Route) -> None:
    respx_mock.get(ORIG).respond(200, content=MP4_BODY, headers=VIDEO)
    respx_mock.get(MOBILE).respond(200, content=MP4_BODY[:200], headers=VIDEO)
    service = make_service(Settings(download_dir=tmp_path))
    best = await service.download("fake", "apollo-11", "best")
    smallest = await service.download("fake", "apollo-11", "smallest")
    assert smallest.rendition == "mobile.mp4"
    assert best.path != smallest.path
    assert Path(best.path).read_bytes() == MP4_BODY


async def test_explicit_dir_and_max_bytes_override_settings(
    tmp_path: Path, respx_mock: respx.MockRouter, details_route: respx.Route
) -> None:
    respx_mock.get(ORIG).respond(200, content=MP4_BODY, headers=VIDEO)
    service = make_service(Settings(download_dir=tmp_path / "settings", max_download_bytes=10))
    result = await service.download("fake", "apollo-11", download_dir=tmp_path / "explicit", max_bytes=10_000)
    assert Path(result.path).parent == (tmp_path / "explicit").resolve()


async def test_settings_max_bytes_applies(tmp_path: Path, respx_mock: respx.MockRouter, details_route: respx.Route) -> None:
    respx_mock.get(ORIG).respond(200, content=MP4_BODY, headers=VIDEO)
    service = make_service(Settings(download_dir=tmp_path, max_download_bytes=10))
    with pytest.raises(OpenFootageError) as exc:
        await service.download("fake", "apollo-11")
    assert exc.value.code is ErrorCode.DOWNLOAD_TOO_LARGE


async def test_default_dir_used_when_unset(
    tmp_path: Path, respx_mock: respx.MockRouter, details_route: respx.Route, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(platformdirs, "user_downloads_dir", lambda: str(tmp_path))
    respx_mock.get(ORIG).respond(200, content=MP4_BODY, headers=VIDEO)
    result = await make_service(Settings()).download("fake", "apollo-11")
    assert Path(result.path).parent == (tmp_path / "openfootage").resolve()


async def test_invalid_max_bytes_rejected(tmp_path: Path) -> None:
    with pytest.raises(OpenFootageError) as exc:
        await make_service(Settings(download_dir=tmp_path)).download("fake", "apollo-11", max_bytes=0)
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT


async def test_invalid_clip_id_rejected_before_network(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    with pytest.raises(OpenFootageError) as exc:
        await make_service(Settings(download_dir=tmp_path)).download("fake", "../etc/passwd")
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT
    assert respx_mock.calls.call_count == 0


async def test_unknown_rendition(tmp_path: Path, details_route: respx.Route) -> None:
    with pytest.raises(OpenFootageError) as exc:
        await make_service(Settings(download_dir=tmp_path)).download("fake", "apollo-11", "huge.mp4")
    assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND


async def test_unknown_source(tmp_path: Path) -> None:
    with pytest.raises(OpenFootageError) as exc:
        await make_service(Settings(download_dir=tmp_path)).download("nope", "apollo-11")
    assert exc.value.code is ErrorCode.UNKNOWN_SOURCE


async def test_resolve_download_timeout(tmp_path: Path, details_route: respx.Route, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from openfootage.providers.base import DownloadTarget

    async def slow(self: FakeProvider, clip_id: str, rendition: str) -> DownloadTarget:
        await asyncio.sleep(10)
        raise AssertionError("unreachable")  # pragma: no cover

    monkeypatch.setattr(FakeProvider, "resolve_download", slow)
    service = make_service(Settings(download_dir=tmp_path, search_deadline_s=0.05))
    with pytest.raises(OpenFootageError) as exc:
        await service.download("fake", "apollo-11")
    assert exc.value.code is ErrorCode.UPSTREAM_TIMEOUT
