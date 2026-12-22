"""Downloads only go to HTTPS hosts on the provider's allowlist, on every redirect hop, and never leak secrets."""

import json
import logging
from pathlib import Path

import httpx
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


HEADER = {"X-Provider-Token": "h3ader-s3cret"}


async def _download_with_headers(root: Path, url: str = MEDIA_URL) -> DownloadResult:
    target = make_target(url=url).model_copy(update={"headers": HEADER})
    return await dl.download(make_http(), provider(), make_clip(), target, root=root, max_bytes=10_000)


async def test_target_headers_are_sent_and_never_shown(
    tmp_path: Path, respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
) -> None:
    route = respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers=VIDEO)
    caplog.set_level(logging.DEBUG)
    result = await _download_with_headers(tmp_path)
    assert route.calls.last.request.headers["X-Provider-Token"] == "h3ader-s3cret"
    target = make_target().model_copy(update={"headers": HEADER})
    shown = [repr(target), str(target), target.model_dump_json(), Path(result.sidecar_path).read_text(encoding="utf-8"), caplog.text]
    assert not any("h3ader-s3cret" in text for text in shown)


async def test_target_headers_follow_same_host_redirects_only(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    same = MEDIA_URL.replace("/files/", "/moved/")
    other = same.replace("https://", "https://cdn1.")
    back = MEDIA_URL.replace("/files/", "/back/")
    respx_mock.get(MEDIA_URL).respond(302, headers={"Location": same})
    second = respx_mock.get(same).respond(302, headers={"Location": other})
    third = respx_mock.get(other).respond(302, headers={"Location": back})
    fourth = respx_mock.get(back).respond(200, content=MP4_BODY, headers=VIDEO)
    await _download_with_headers(tmp_path)
    assert second.calls.last.request.headers["X-Provider-Token"] == "h3ader-s3cret"
    assert "X-Provider-Token" not in third.calls.last.request.headers
    # Once another host chose the next URL, the header stays dropped, even back on the first host.
    assert "X-Provider-Token" not in fourth.calls.last.request.headers


async def test_target_headers_are_dropped_on_another_port(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    other_port = MEDIA_URL.replace(".example/", ".example:8443/")
    seen: list[tuple[int | None, bool]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.port, "X-Provider-Token" in request.headers))
        if request.url.port is None:
            return httpx.Response(302, headers={"Location": other_port})
        return httpx.Response(200, content=MP4_BODY, headers=VIDEO)

    respx_mock.route().mock(side_effect=answer)
    await _download_with_headers(tmp_path)
    assert seen == [(None, True), (8443, False)]


async def test_target_headers_absent_from_errors(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(403)
    with pytest.raises(OpenFootageError) as exc:
        await _download_with_headers(tmp_path)
    assert "h3ader-s3cret" not in str(exc.value)


@pytest.mark.parametrize("location", ["https://[broken/x.mp4", "https://media.fake-footage.example:port/x", "https://xn--0.example/x"])
async def test_malformed_redirect_or_target_is_a_clean_error(tmp_path: Path, respx_mock: respx.MockRouter, location: str) -> None:
    respx_mock.get(MEDIA_URL).respond(302, headers={"Location": location})
    for url in (MEDIA_URL, location):
        with pytest.raises(OpenFootageError) as exc:
            await dl.download(make_http(), provider(), make_clip(), make_target(url=url), root=tmp_path, max_bytes=10_000)
        assert exc.value.code in (ErrorCode.DOWNLOAD_FAILED, ErrorCode.HOST_NOT_ALLOWED)
