"""Downloads only go to HTTPS hosts on the provider's allowlist, on every redirect hop, and never leak secrets."""

import json
import logging
from pathlib import Path

import pytest
import respx

from openfootage import download as dl
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.models import DownloadResult
from tests.download_support import MEDIA_URL, MP4_BODY, make_clip, make_http, make_target, provider

VIDEO = {"Content-Type": "video/mp4"}


async def _download(root: Path, url: str = MEDIA_URL) -> DownloadResult:
    return await dl.download(make_http(), provider(), make_clip(), make_target(url=url), root=root, max_bytes=10_000)


async def test_redirect_to_foreign_host_rejected(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(302, headers={"Location": "https://evil.example/x.mp4"})
    evil = respx_mock.get("https://evil.example/x.mp4").respond(200, content=MP4_BODY, headers=VIDEO)
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path)
    assert exc.value.code is ErrorCode.HOST_NOT_ALLOWED
    assert not evil.called
    assert list(tmp_path.iterdir()) == []


async def test_redirect_to_http_rejected(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    plain = MEDIA_URL.replace("https://", "http://")
    respx_mock.get(MEDIA_URL).respond(301, headers={"Location": plain})
    downgraded = respx_mock.get(plain).respond(200, content=MP4_BODY, headers=VIDEO)
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path)
    assert exc.value.code is ErrorCode.HOST_NOT_ALLOWED
    assert not downgraded.called


async def test_initial_foreign_url_rejected_without_request(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path, url="https://evil.example/x.mp4")
    assert exc.value.code is ErrorCode.HOST_NOT_ALLOWED
    assert respx_mock.calls.call_count == 0


async def test_allowed_redirect_followed(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    cdn = MEDIA_URL.replace("https://", "https://cdn1.")
    respx_mock.get(MEDIA_URL).respond(302, headers={"Location": cdn})
    respx_mock.get(cdn).respond(200, content=MP4_BODY, headers=VIDEO)
    result = await _download(tmp_path)
    assert Path(result.path).read_bytes() == MP4_BODY


async def test_secrets_redacted_in_sidecar_and_logs(tmp_path: Path, respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture) -> None:
    url = MEDIA_URL + "?api_key=s3cret&token=t0ken"
    respx_mock.get(url).respond(200, content=MP4_BODY, headers=VIDEO)
    caplog.set_level(logging.DEBUG, logger="openfootage")
    result = await _download(tmp_path, url=url)
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("openfootage"))
    sidecar = Path(result.sidecar_path).read_text(encoding="utf-8")
    assert "s3cret" not in sidecar and "t0ken" not in sidecar
    assert "api_key=REDACTED" in json.loads(sidecar)["media_url"]
    assert "REDACTED" in ours
    assert "s3cret" not in ours and "t0ken" not in ours
    assert "s3cret" not in result.model_dump_json()


async def test_secrets_redacted_in_errors(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    url = MEDIA_URL + "?key=s3cret"
    respx_mock.get(url).respond(200, content=b"<html>error</html>", headers={"Content-Type": "text/html"})
    with pytest.raises(OpenFootageError) as exc:
        await _download(tmp_path, url=url)
    assert "s3cret" not in str(exc.value)
