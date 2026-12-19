"""Only video bytes are kept: the Content-Type must be video-like and the first bytes must match a video signature."""

from pathlib import Path

import pytest
import respx

from openfootage import download as dl
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.models import DownloadResult
from tests.download_support import MEDIA_URL, MP4_BODY, make_clip, make_http, make_target, provider

HTML = b"<!DOCTYPE html><html><body>Not found</body></html>"


async def _download(root: Path) -> DownloadResult:
    return await dl.download(make_http(), provider(), make_clip(), make_target(), root=root, max_bytes=10_000)


async def test_html_body_with_video_header_rejected(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=HTML, headers={"Content-Type": "video/mp4"})
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path)
    assert exc.value.code is ErrorCode.DOWNLOAD_BAD_CONTENT
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("content_type", ["text/html; charset=utf-8", "application/json", "text/plain", "image/jpeg"])
async def test_non_video_content_type_rejected(tmp_path: Path, respx_mock: respx.MockRouter, content_type: str) -> None:
    route = respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": content_type})
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path)
    assert exc.value.code is ErrorCode.DOWNLOAD_BAD_CONTENT
    assert route.call_count == 1
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "content_type", ["video/mp4", "Video/QuickTime", "application/ogg", "application/mp4", "application/octet-stream", None]
)
async def test_video_like_content_types_accepted(tmp_path: Path, respx_mock: respx.MockRouter, content_type: str | None) -> None:
    headers = {"Content-Type": content_type} if content_type else {}
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers=headers)
    result = await _download(tmp_path)
    assert Path(result.path).exists()


async def test_short_non_video_body_rejected(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=b"oops", headers={"Content-Type": "video/mp4"})
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path)
    assert exc.value.code is ErrorCode.DOWNLOAD_BAD_CONTENT


async def test_empty_body_rejected(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=b"", headers={"Content-Type": "video/mp4"})
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path)
    assert exc.value.code is ErrorCode.DOWNLOAD_BAD_CONTENT
    assert list(tmp_path.iterdir()) == []
