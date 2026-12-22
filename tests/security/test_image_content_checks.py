"""v0.3: content checks bind the media type. An image clip only yields image bytes, a video clip only video bytes."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import pytest
import respx

from openfootage import download as dl
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.models import SIDECAR_SCHEMA, DownloadResult, MediaType
from tests.download_support import MEDIA_URL, MP4_BODY, make_clip, make_http, make_target, provider

JPEG: Final = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 600
PNG: Final = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 600
GIF87: Final = b"GIF87a" + b"\x00" * 600
GIF89: Final = b"GIF89a" + b"\x00" * 600
WEBP: Final = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 600
TIFF_LE: Final = b"II*\x00\x08\x00\x00\x00" + b"\x00" * 600
TIFF_BE: Final = b"MM\x00*\x00\x00\x00\x08" + b"\x00" * 600
AVIF: Final = b"\x00\x00\x00\x1cftypavif\x00\x00\x00\x00avifmif1" + b"\x00" * 600
AVIS: Final = b"\x00\x00\x00\x1cftypavis\x00\x00\x00\x00avismsf1" + b"\x00" * 600
SVG: Final = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>'
HTML: Final = b"<!DOCTYPE html><html><body>Not found</body></html>"


@pytest.mark.parametrize(
    ("head", "mime", "kind"),
    [
        (JPEG, "image/jpeg", "jpeg"),
        (PNG, "image/png", "png"),
        (GIF87, "image/gif", "gif"),
        (GIF89, "image/gif", "gif"),
        (WEBP, "image/webp", "webp"),
        (TIFF_LE, "image/tiff", "tiff"),
        (TIFF_BE, "image/tiff", "tiff"),
        (AVIF, "image/avif", "avif"),
        (AVIS, "image/avif", "avif"),
        (JPEG, "", "jpeg"),
        (MP4_BODY, "image/avif", None),
        (HTML, "image/jpeg", None),
        (b"RIFF\x24\x00\x00\x00WAVEfmt ", "image/webp", None),
        (b"", "image/png", None),
        (SVG, "image/svg+xml", "svg"),
        (b'<?xml version="1.0"?>\n<svg/>', "image/svg+xml", "svg"),
        (b"\xef\xbb\xbf \n\t<svg/>", "image/svg+xml", "svg"),
        (b'<?xml version="1.0"?><html xmlns="http://www.w3.org/1999/xhtml"><script/></html>', "image/svg+xml", None),
        (b'<?xml version="1.0"?><!-- drawing --><svg:svg/>', "image/svg+xml", None),
        (b'<?xml version="1.0"?><html><svg/></html>', "image/svg+xml", None),
        (b"<!-- x -->" * 60 + b'<!DOCTYPE svg PUBLIC "a" "b" [<!ENTITY n "u">]>\n<svg>', "image/svg+xml", "svg"),
        (b"<!-- x -->" * 200 + b"<html>", "image/svg+xml", None),  # must not backtrack
        (b" " * 2100 + b"<svg/>", "image/svg+xml", None),
        (SVG, "image/png", None),
        (SVG, "", None),
        (HTML, "image/svg+xml", None),
    ],
)
def test_sniff_image(head: bytes, mime: str, kind: str | None) -> None:
    assert dl.sniff_image(head[: dl.SNIFF_BYTES], mime) == kind


def test_sniff_bytes_cover_the_svg_window() -> None:
    assert dl.SNIFF_BYTES == 2048


IMAGE_URL: Final = MEDIA_URL.replace(".mp4", ".jpg")


async def _download(root: Path, media_type: MediaType, ext: str = "jpg", max_bytes: int = 10_000) -> DownloadResult:
    url = IMAGE_URL if media_type is MediaType.IMAGE else MEDIA_URL
    clip = make_clip(media_type=media_type)
    return await dl.download(
        make_http(), provider(), clip, make_target(url=url, rendition_id=f"orig.{ext}", ext=ext), root=root, max_bytes=max_bytes
    )


@pytest.mark.parametrize(
    ("body", "content_type", "ext"),
    [
        (JPEG, "image/jpeg", "jpg"),
        (PNG, "image/png", "png"),
        (GIF89, "image/gif", "gif"),
        (WEBP, "image/webp", "webp"),
        (TIFF_LE, "image/tiff", "tif"),
        (AVIF, "image/avif", "avif"),
        (SVG, "image/svg+xml", "svg"),
        (JPEG, "application/octet-stream", "jpeg"),
        (PNG, None, "png"),
    ],
)
async def test_image_signatures_accepted(
    tmp_path: Path, respx_mock: respx.MockRouter, body: bytes, content_type: str | None, ext: str
) -> None:
    respx_mock.get(IMAGE_URL).respond(200, content=body, headers={"Content-Type": content_type} if content_type else {})
    result = await _download(tmp_path, MediaType.IMAGE, ext)
    assert Path(result.path).read_bytes() == body
    assert result.path.endswith(f".{ext}")
    sidecar = json.loads(Path(result.sidecar_path).read_text(encoding="utf-8"))
    assert sidecar["media_type"] == "image"
    assert sidecar["schema_version"] == SIDECAR_SCHEMA


@pytest.mark.parametrize(
    ("body", "content_type"),
    [
        (MP4_BODY, "image/jpeg"),
        (MP4_BODY, "application/octet-stream"),
        (JPEG, "video/mp4"),
        (JPEG, "text/html"),
        (HTML, "image/jpeg"),
        (SVG, "image/png"),
        (SVG, "application/octet-stream"),
    ],
)
async def test_image_clip_rejects_other_content(tmp_path: Path, respx_mock: respx.MockRouter, body: bytes, content_type: str) -> None:
    respx_mock.get(IMAGE_URL).respond(200, content=body, headers={"Content-Type": content_type})
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path, MediaType.IMAGE)
    assert exc.value.code is ErrorCode.DOWNLOAD_BAD_CONTENT
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("body", [JPEG, PNG, GIF89, AVIF, WEBP, TIFF_LE])
async def test_video_clip_rejects_image_bytes(tmp_path: Path, respx_mock: respx.MockRouter, body: bytes) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=body, headers={"Content-Type": "application/octet-stream"})
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path, MediaType.VIDEO, "mp4")
    assert exc.value.code is ErrorCode.DOWNLOAD_BAD_CONTENT


async def test_video_clip_still_accepts_mp4(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    result = await _download(tmp_path, MediaType.VIDEO, "mp4")
    assert json.loads(Path(result.sidecar_path).read_text(encoding="utf-8"))["media_type"] == "video"


async def test_image_size_cap(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(IMAGE_URL).respond(200, content=JPEG, headers={"Content-Type": "image/jpeg"})
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path, MediaType.IMAGE, max_bytes=100)
    assert exc.value.code is ErrorCode.DOWNLOAD_TOO_LARGE


@pytest.mark.parametrize("ext", ["jpg", "jpeg", "png", "gif", "webp", "tif", "tiff", "avif", "svg"])
def test_image_extensions_are_safe(ext: str) -> None:
    assert dl.safe_filename("nasa", "x", "r", "t", ext).endswith(f".{ext}")


def test_v01_sidecar_is_still_recognised(tmp_path: Path) -> None:
    path = tmp_path / "a.mp4"
    path.write_bytes(MP4_BODY)
    sidecar = dl.build_sidecar(make_clip(), make_target(), hashlib.sha256(MP4_BODY).hexdigest(), datetime.now(UTC))
    sidecar["schema_version"] = "openfootage.sidecar/1"
    del sidecar["media_type"]
    dl.sidecar_for(path).write_text(json.dumps(sidecar), encoding="utf-8")
    result = dl.existing_download(path, "orig.mp4")
    assert result is not None
    assert result.already_present is True
    sidecar["schema_version"] = "openfootage.sidecar/9"
    dl.sidecar_for(path).write_text(json.dumps(sidecar), encoding="utf-8")
    assert dl.existing_download(path, "orig.mp4") is None
