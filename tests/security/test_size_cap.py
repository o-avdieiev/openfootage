"""The size cap is enforced against Content-Length and again while streaming."""

from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import respx

from openfootage import download as dl
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.models import DownloadResult
from tests.download_support import MEDIA_URL, MP4_BODY, make_clip, make_http, make_target, provider


async def _download(root: Path, max_bytes: int) -> DownloadResult:
    return await dl.download(make_http(), provider(), make_clip(), make_target(), root=root, max_bytes=max_bytes)


async def test_oversize_by_header_rejected(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path, max_bytes=len(MP4_BODY) - 1)
    assert exc.value.code is ErrorCode.DOWNLOAD_TOO_LARGE
    assert str(len(MP4_BODY) - 1) in exc.value.model_message()
    assert list(tmp_path.iterdir()) == []


async def test_oversize_by_stream_rejected(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    class NoLength(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            for start in range(0, len(MP4_BODY), 100):
                yield MP4_BODY[start : start + 100]

    respx_mock.get(MEDIA_URL).mock(return_value=httpx.Response(200, headers={"Content-Type": "video/mp4"}, stream=NoLength()))
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path, max_bytes=500)
    assert exc.value.code is ErrorCode.DOWNLOAD_TOO_LARGE
    assert list(tmp_path.iterdir()) == []


async def test_lying_content_length_caught_while_streaming(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    class Lying(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield MP4_BODY

    headers = {"Content-Type": "video/mp4", "Content-Length": "10"}
    respx_mock.get(MEDIA_URL).mock(return_value=httpx.Response(200, headers=headers, stream=Lying()))
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path, max_bytes=500)
    assert exc.value.code is ErrorCode.DOWNLOAD_TOO_LARGE


async def test_invalid_content_length_ignored(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    class Plain(httpx.AsyncByteStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            yield MP4_BODY

    headers = {"Content-Type": "video/mp4", "Content-Length": "abc"}
    respx_mock.get(MEDIA_URL).mock(return_value=httpx.Response(200, headers=headers, stream=Plain()))
    result = await _download(tmp_path, max_bytes=10_000)
    assert result.bytes == len(MP4_BODY)


async def test_exactly_at_cap_is_accepted(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    result = await _download(tmp_path, max_bytes=len(MP4_BODY))
    assert result.bytes == len(MP4_BODY)
