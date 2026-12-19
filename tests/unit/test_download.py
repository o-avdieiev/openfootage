import hashlib
import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import platformdirs
import pytest
import respx

from openfootage import download as dl
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.models import SIDECAR_SCHEMA, License
from tests.download_support import MEDIA_URL, MP4_BODY, make_clip, make_http, make_target, provider

# --- filenames -------------------------------------------------------------------------------------------------


def test_filename_scheme() -> None:
    name = dl.safe_filename("nasa", "apollo 11", "orig.mp4", "Apollo 11: Launch Day!", "mp4")
    digest = hashlib.sha1(b"apollo 11\x00orig.mp4").hexdigest()[:12]
    assert name == f"nasa-{digest}-apollo-11-launch-day.mp4"


def test_slug_is_ascii_and_bounded() -> None:
    name = dl.safe_filename("commons", "x", "r", "Été à Zürich — 東京 " + "long " * 40, "webm")
    stem = name.removesuffix(".webm")
    slug = stem.split("-", 2)[2]
    assert name.isascii()
    assert len(slug) <= 60
    assert slug.startswith("ete-a-zurich")
    assert not slug.endswith("-")


def test_empty_slug_falls_back() -> None:
    assert dl.safe_filename("nasa", "x", "r", "東京 !!!", "mp4").endswith("-clip.mp4")


@pytest.mark.parametrize(
    ("ext", "expected"), [("MP4", "mp4"), ("mov", "mov"), ("webm", "webm"), ("exe", "bin"), ("", "bin"), ("../x", "bin")]
)
def test_extension_whitelist(ext: str, expected: str) -> None:
    assert dl.safe_filename("nasa", "x", "r", "t", ext).endswith(f".{expected}")


def test_two_renditions_of_one_clip_get_different_names() -> None:
    a = dl.safe_filename("nasa", "clip", "orig.mp4", "Title", "mp4")
    b = dl.safe_filename("nasa", "clip", "mobile.mp4", "Title", "mp4")
    assert a != b


def test_invalid_source_rejected() -> None:
    with pytest.raises(OpenFootageError) as exc:
        dl.safe_filename("../evil", "x", "r", "t", "mp4")
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT


def test_sidecar_for() -> None:
    assert dl.sidecar_for(Path("/r/a.mp4")) == Path("/r/a.mp4.license.json")


def test_default_download_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(platformdirs, "user_downloads_dir", lambda: str(tmp_path))
    assert dl.default_download_dir() == tmp_path / "openfootage"


# --- sniffing --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("head", "kind"),
    [
        (b"\x00\x00\x00\x18ftypmp42", "mp4/mov"),
        (b"\x00\x00\x00\x08moov", "mp4/mov"),
        (b"\x00\x00\x00\x08mdat", "mp4/mov"),
        (b"\x00\x00\x00\x08wide", "mp4/mov"),
        (b"\x00\x00\x00\x08free", "mp4/mov"),
        (b"\x00\x00\x00\x08skip", "mp4/mov"),
        (b"\x1a\x45\xdf\xa3\x01\x00", "webm"),
        (b"OggS\x00\x02", "ogg"),
        (b"\x00\x00\x01\xba\x44", "mpeg-ps"),
        (b"\x47\x40\x00\x10", "mpeg-ts"),
        (b"RIFF\x00\x00\x00\x00AVI LIST", "avi"),
        (b"<!DOCTYPE html>", None),
        (b"RIFF\x00\x00\x00\x00WAVE", None),
        (b"", None),
    ],
)
def test_sniff_video(head: bytes, kind: str | None) -> None:
    assert dl.sniff_video(head) == kind


# --- sidecar and idempotency -----------------------------------------------------------------------------------


def test_build_sidecar_contents() -> None:
    clip = make_clip()
    target = make_target(url=MEDIA_URL + "?key=s3cret&x=1")
    sidecar = dl.build_sidecar(clip, target, "ab" * 32, datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))
    assert sidecar["schema_version"] == SIDECAR_SCHEMA
    assert sidecar["source"] == "fake"
    assert sidecar["clip_id"] == "apollo-11"
    assert sidecar["sha256"] == "ab" * 32
    assert sidecar["retrieved_at"] == "2026-01-02T03:04:05Z"
    assert sidecar["media_url"] == MEDIA_URL + "?key=REDACTED&x=1"
    rendition = sidecar["rendition"]
    assert isinstance(rendition, dict)
    assert rendition["id"] == "orig.mp4"
    assert rendition["url"] == MEDIA_URL + "?key=REDACTED&x=1"
    assert sidecar["attribution_text"] == clip.license.attribution_text
    assert License.model_validate_json(json.dumps(sidecar["license"])) == clip.license
    assert "s3cret" not in json.dumps(sidecar)


def _write_pair(path: Path, body: bytes, rendition: str, sha: str | None = None) -> None:
    path.write_bytes(body)
    sidecar = dl.build_sidecar(make_clip(), make_target(rendition_id=rendition), sha or hashlib.sha256(body).hexdigest(), datetime.now(UTC))
    dl.sidecar_for(path).write_text(json.dumps(sidecar))


def test_existing_download_reused(tmp_path: Path) -> None:
    path = tmp_path / "a.mp4"
    _write_pair(path, MP4_BODY, "orig.mp4")
    result = dl.existing_download(path, "orig.mp4")
    assert result is not None
    assert result.already_present is True
    assert result.bytes == len(MP4_BODY)
    assert result.rendition == "orig.mp4"
    assert result.license == make_clip().license


def test_existing_download_other_rendition_not_reused(tmp_path: Path) -> None:
    path = tmp_path / "a.mp4"
    _write_pair(path, MP4_BODY, "mobile.mp4")
    assert dl.existing_download(path, "orig.mp4") is None


def test_existing_download_checksum_mismatch_not_reused(tmp_path: Path) -> None:
    path = tmp_path / "a.mp4"
    _write_pair(path, MP4_BODY, "orig.mp4", sha="00" * 32)
    assert dl.existing_download(path, "orig.mp4") is None


def test_existing_download_missing_or_corrupt(tmp_path: Path) -> None:
    path = tmp_path / "a.mp4"
    assert dl.existing_download(path, "orig.mp4") is None
    path.write_bytes(MP4_BODY)
    assert dl.existing_download(path, "orig.mp4") is None  # no sidecar
    dl.sidecar_for(path).write_text("{not json")
    assert dl.existing_download(path, "orig.mp4") is None
    dl.sidecar_for(path).write_text(json.dumps({"schema_version": "other", "rendition": {"id": "orig.mp4"}}))
    assert dl.existing_download(path, "orig.mp4") is None


# --- download --------------------------------------------------------------------------------------------------


async def test_download_writes_file_and_sidecar(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    root = tmp_path / "downloads"
    result = await dl.download(make_http(), provider(), make_clip(), make_target(), root=root, max_bytes=10_000)
    path = Path(result.path)
    assert path.parent == root.resolve()
    assert path.read_bytes() == MP4_BODY
    assert result.sha256 == hashlib.sha256(MP4_BODY).hexdigest()
    assert result.bytes == len(MP4_BODY)
    assert result.already_present is False
    assert result.rendition == "orig.mp4"
    sidecar = json.loads(Path(result.sidecar_path).read_text(encoding="utf-8"))
    assert sidecar["sha256"] == result.sha256
    assert sidecar["rendition"]["id"] == "orig.mp4"
    assert sorted(p.name for p in root.iterdir()) == sorted([path.name, path.name + ".license.json"])


async def test_download_is_idempotent(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    first = await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=10_000)
    second = await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=10_000)
    assert route.call_count == 1
    assert second.already_present is True
    assert second.path == first.path


async def test_already_present_returns_fresh_license_and_refreshes_sidecar(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    first = await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=10_000)
    old_sidecar = json.loads(Path(first.sidecar_path).read_text(encoding="utf-8"))
    # The licence changed upstream (or a mapping bug was fixed) since the first download.
    clip = make_clip()
    stricter = clip.license.model_copy(update={"commercial_use": None, "attribution_text": "new credit"})
    clip = clip.model_copy(update={"license": stricter})
    second = await dl.download(make_http(), provider(), clip, make_target(), root=tmp_path, max_bytes=10_000)
    assert second.already_present is True
    assert second.license == stricter
    sidecar = json.loads(Path(second.sidecar_path).read_text(encoding="utf-8"))
    assert License.model_validate_json(json.dumps(sidecar["license"])) == stricter
    assert sidecar["attribution_text"] == "new credit"
    assert sidecar["retrieved_at"] == old_sidecar["retrieved_at"]
    assert "license_checked_at" in sidecar
    assert sidecar["sha256"] == first.sha256


async def test_already_present_with_same_license_leaves_sidecar_untouched(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    first = await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=10_000)
    before = Path(first.sidecar_path).read_text(encoding="utf-8")
    second = await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=10_000)
    assert second.license == make_clip().license
    assert Path(second.sidecar_path).read_text(encoding="utf-8") == before


async def test_already_present_sidecar_refresh_failure_is_reported(
    tmp_path: Path, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch
) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=10_000)
    clip = make_clip()
    clip = clip.model_copy(update={"license": clip.license.model_copy(update={"commercial_use": None})})

    def fail(_path: Path, _data: object) -> None:
        raise OSError("read-only")

    monkeypatch.setattr(dl, "atomic_write_json", fail)
    with pytest.raises(OpenFootageError) as exc:
        await dl.download(make_http(), provider(), clip, make_target(), root=tmp_path, max_bytes=10_000)
    assert exc.value.code is ErrorCode.DOWNLOAD_FAILED


async def test_download_replaces_file_of_other_rendition(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    clip, target = make_clip(), make_target()
    path = dl.target_path(tmp_path, dl.safe_filename("fake", clip.clip_id, "orig.mp4", clip.title, "mp4"))
    _write_pair(path, b"stale", "mobile.mp4")
    result = await dl.download(make_http(), provider(), clip, target, root=tmp_path, max_bytes=10_000)
    assert route.call_count == 1
    assert result.already_present is False
    assert path.read_bytes() == MP4_BODY


@pytest.mark.parametrize("prefix", ["md5", "sha1", "sha256"])
async def test_checksum_verified(tmp_path: Path, respx_mock: respx.MockRouter, prefix: str) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    checksum = f"{prefix}:{hashlib.new(prefix, MP4_BODY).hexdigest().upper()}"
    result = await dl.download(make_http(), provider(), make_clip(), make_target(checksum=checksum), root=tmp_path, max_bytes=10_000)
    assert Path(result.path).exists()


async def test_unknown_checksum_algorithm_is_ignored(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    target = make_target(checksum="crc32:deadbeef")
    result = await dl.download(make_http(), provider(), make_clip(), target, root=tmp_path, max_bytes=10_000)
    assert Path(result.path).exists()


async def test_md5_mismatch_rejected_and_temp_removed(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    target = make_target(checksum="md5:" + "0" * 32)
    with pytest.raises(OpenFootageError) as exc:
        await dl.download(make_http(), provider(), make_clip(), target, root=tmp_path, max_bytes=10_000)
    assert exc.value.code is ErrorCode.DOWNLOAD_FAILED
    assert "checksum" in exc.value.model_message()
    assert list(tmp_path.iterdir()) == []


async def test_transport_error_mid_stream_cleans_temp(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield MP4_BODY[:20]
            raise httpx.ReadError("connection reset")

    respx_mock.get(MEDIA_URL).mock(return_value=httpx.Response(200, headers={"Content-Type": "video/mp4"}, stream=Broken()))
    with pytest.raises(OpenFootageError) as exc:
        await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=10_000)
    assert exc.value.code is ErrorCode.DOWNLOAD_FAILED
    assert list(tmp_path.iterdir()) == []


async def test_write_error_becomes_download_failed(tmp_path: Path, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})

    def boom(src: object, dst: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OpenFootageError) as exc:
        await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=10_000)
    assert exc.value.code is ErrorCode.DOWNLOAD_FAILED
    assert "PermissionError" in exc.value.model_message()
    assert list(tmp_path.iterdir()) == []


async def test_cancellation_cleans_temp(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    class Cancelled(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield MP4_BODY[:20]
            raise KeyboardInterrupt

    respx_mock.get(MEDIA_URL).mock(return_value=httpx.Response(200, headers={"Content-Type": "video/mp4"}, stream=Cancelled()))
    with pytest.raises(KeyboardInterrupt):
        await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=10_000)
    assert list(tmp_path.iterdir()) == []


def test_atomic_write_json_leaves_no_temp(tmp_path: Path) -> None:
    path = tmp_path / "x.json"
    dl.atomic_write_json(path, {"a": 1})
    assert json.loads(path.read_text(encoding="utf-8")) == {"a": 1}
    assert os.listdir(tmp_path) == ["x.json"]


async def test_sidecar_write_failure_removes_media(tmp_path: Path, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})

    def boom(path: Path, data: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(dl, "atomic_write_json", boom)
    with pytest.raises(OpenFootageError) as exc:
        await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=10_000)
    assert exc.value.code is ErrorCode.DOWNLOAD_FAILED
    assert list(tmp_path.iterdir()) == []


async def test_unwritable_root_becomes_download_failed(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    root = tmp_path / "file"
    root.write_text("not a directory")
    with pytest.raises(OpenFootageError) as exc:
        await dl.download(make_http(), provider(), make_clip(), make_target(), root=root / "sub", max_bytes=10_000)
    assert exc.value.code is ErrorCode.DOWNLOAD_FAILED
    assert respx_mock.calls.call_count == 0


def test_atomic_write_json_cleans_temp_on_failure(tmp_path: Path) -> None:
    with pytest.raises(TypeError):
        dl.atomic_write_json(tmp_path / "x.json", {"a": object()})  # type: ignore[dict-item]
    assert os.listdir(tmp_path) == []


async def test_multi_chunk_download(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    body = MP4_BODY + b"\x01" * (dl.CHUNK_BYTES * 2)
    respx_mock.get(MEDIA_URL).respond(200, content=body, headers={"Content-Type": "video/mp4"})
    result = await dl.download(make_http(), provider(), make_clip(), make_target(), root=tmp_path, max_bytes=len(body))
    assert result.sha256 == hashlib.sha256(body).hexdigest()
    assert Path(result.path).read_bytes() == body


def test_target_path_rejects_overlong_foreign_name(tmp_path: Path) -> None:
    with pytest.raises(OpenFootageError) as exc:
        dl.target_path(tmp_path, "a" * 300)
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT
