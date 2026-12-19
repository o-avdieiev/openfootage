import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import JsonValue, SecretStr

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient
from openfootage.models import Caveat, Confidence, License, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS, pexels
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch, ServerFilter
from openfootage.providers.pexels import PexelsProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "pexels"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "pexels"
TEST_KEY = "test-key-not-real-pexels"
SEARCH_URL = "https://api.pexels.com/v1/videos/search"
VIDEO_URL = "https://api.pexels.com/v1/videos/videos/"
VIDEO_ID = "2499611"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def search_request(offset: int = 0, size: int = 10, min_height: int | None = None) -> ProviderSearch:
    return ProviderSearch(
        query="nature", offset=offset, size=size, filters=MetadataFilters(min_height=min_height), deadline=time.monotonic() + 60
    )


def route_video(respx_mock: respx.MockRouter, body: JsonValue | httpx.Response = None) -> respx.Route:
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load("video.json"))
    return respx_mock.get(url__startswith=VIDEO_URL).mock(return_value=response)


class TestPexelsContract(ProviderContract):
    def settings(self) -> Settings:
        return Settings(pexels_api_key=SecretStr(TEST_KEY))

    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return PexelsProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        """A full page of 10: the three fixture videos cycled with distinct ids (so paging tests see a non-short page)."""
        body = load("search_page.json")
        videos = body["videos"]
        body["videos"] = [{**videos[i % 3], "id": videos[i % 3]["id"] + 10_000_000 * (i // 3)} for i in range(10)]
        body["per_page"] = 10
        result: JsonValue = body
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_page.json")
        body["videos"].append({"id": "not-a-number", "url": 5})
        return body, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_video(respx_mock)
        return VIDEO_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__startswith=SEARCH_URL).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        first, start = divmod(offset, size)
        pages = [first + 1] if start == 0 else [first + 1, first + 2]
        return [{"query": "apollo", "page": str(p), "per_page": str(size)} for p in pages]

    def error_200_fixture(self) -> JsonValue:
        # Synthetic: the documentation shows no HTTP-200 error body; any body without a "videos" list is treated as one.
        return {"error": "Something went wrong"}

    # --- info --------------------------------------------------------------------------------------------------

    def test_info(self, provider: Provider) -> None:
        info = provider.info
        assert info.id == "pexels"
        assert info.requires_key == "OPENFOOTAGE_PEXELS_API_KEY"
        assert info.max_page_size == 80
        assert info.max_offset is None
        assert info.server_side_filters == frozenset({ServerFilter.MIN_HEIGHT})
        assert (info.max_concurrency, info.min_interval_s) == (1, 1.0)
        assert info.download_host_suffixes == ("videos.pexels.com",)

    def test_registered(self) -> None:
        assert PexelsProvider in BUILTIN_PROVIDERS

    # --- search ------------------------------------------------------------------------------------------------

    async def test_search_maps_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_page.json")))
        page = await provider.search(search_request(size=3))
        assert route.calls.last.request.headers["Authorization"] == TEST_KEY
        assert page.native_count == 3
        assert page.total == 2431
        assert page.exhausted is False
        first, second, third = page.clips
        assert first.clip_id == "1093662"
        assert first.title == "Water crashing over the rocks"
        assert first.page_url == "https://www.pexels.com/video/water-crashing-over-the-rocks-1093662/"
        assert first.creator == "Peter Fowler"
        assert (first.duration_s, first.width, first.height) == (8.0, 1920, 1080)
        assert first.thumbnail_url is not None and first.thumbnail_url.startswith("https://images.pexels.com/videos/1093662/")
        assert first.description is None
        assert second.title == "Aerial view of a forest"
        assert third.title == "Pexels video 3571264"
        assert first.license.id == licenses.PEXELS_LICENSE

    async def test_short_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, load("search_page.json"))
        assert page.exhausted  # 3 results for a page size of 10

    async def test_no_next_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        del body["next_page"]
        self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(size=3))
        assert page.exhausted

    async def test_page_size_is_capped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(size=500))
        assert route.calls.last.request.url.params["per_page"] == "80"

    @pytest.mark.parametrize(
        ("min_height", "size"),
        [(None, None), (480, None), (720, "small"), (1000, "small"), (1080, "medium"), (1440, "medium"), (2160, "large")],
    )
    async def test_min_height_maps_to_size(
        self, provider: Provider, respx_mock: respx.MockRouter, min_height: int | None, size: str | None
    ) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(min_height=min_height))
        assert route.calls.last.request.url.params.get("size") == size

    async def test_bad_records_are_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        body["videos"][0]["id"] = 0
        body["videos"][1] = "odd"
        page = await self.search_with(provider, respx_mock, body)
        assert len(page.clips) == page.native_count == 3
        assert [c.unusable_reason for c in page.clips[:2]] == ["unusable record", "unusable record"]
        assert page.clips[2].unusable_reason is None

    async def test_missing_optional_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        video = body["videos"][0]
        for field in ("url", "image", "duration", "user", "width", "height"):
            del video[field]
        page = await self.search_with(provider, respx_mock, body)
        clip = page.clips[0]
        assert clip.title == "Pexels video 1093662"
        assert clip.page_url == "https://www.pexels.com/video/1093662/"
        assert clip.thumbnail_url == "https://images.pexels.com/videos/1093662/pictures/preview-0.jpg"
        assert clip.creator is None
        assert (clip.duration_s, clip.width, clip.height) == (None, None, None)
        assert clip.license.attribution_text.startswith('"Pexels video 1093662" — courtesy Pexels')

    async def test_off_site_urls_are_not_trusted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        video = body["videos"][0]
        video["url"] = "https://evil.example/video/x-1093662/"
        video["image"] = "http://images.pexels.com/x.jpg"
        video["video_pictures"] = [5, {"picture": "http://insecure.example/p.jpg"}]
        page = await self.search_with(provider, respx_mock, body)
        clip = page.clips[0]
        assert clip.page_url == "https://www.pexels.com/video/1093662/"
        assert clip.thumbnail_url is None

    async def test_unexpected_shape_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        with pytest.raises(OpenFootageError) as exc:
            await self.search_with(provider, respx_mock, [1, 2])
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_403_is_rejected_key(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(403, text="Forbidden"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    async def test_400_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(400, text="bad"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_429_is_rate_limited(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(429, headers={"Retry-After": "0"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.RATE_LIMITED

    # --- details -----------------------------------------------------------------------------------------------

    async def test_details_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_video(respx_mock)
        details = await provider.details(VIDEO_ID)
        assert str(route.calls.last.request.url) == VIDEO_URL + VIDEO_ID
        assert route.calls.last.request.headers["Authorization"] == TEST_KEY
        assert details.clip.title == "Aerial view of a forest"
        assert details.clip.creator == "Kelly"
        assert [r.id for r in details.renditions] == ["9800001", "9800002", "9800003", "9800004"]
        uhd = details.renditions[0]
        assert (uhd.width, uhd.height, uhd.container, uhd.bytes) == (3840, 2160, "mp4", None)
        assert all(r.url.startswith("https://videos.pexels.com/") for r in details.renditions)

    async def test_rendition_ids_fall_back_and_stay_unique(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("video.json")
        files = body["video_files"][:2]
        for file in files:
            del file["id"]
        files.append({**files[0]})
        files.append({"file_type": "video/quicktime", "link": "https://videos.pexels.com/x.mov"})
        files.append({"id": 7, "file_type": None, "link": "https://videos.pexels.com/y"})
        files.append("odd")
        body["video_files"] = files
        route_video(respx_mock, body)
        details = await provider.details(VIDEO_ID)
        assert [(r.id, r.container) for r in details.renditions] == [
            ("uhd-3840x2160", "mp4"),
            ("hd-1920x1080", "mp4"),
            ("file-3", "mov"),
            ("7", "mp4"),
        ]

    async def test_details_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock, httpx.Response(404, json={"status": 404, "code": "Not Found"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_rejected_key(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock, httpx.Response(401, json=load("error_401.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    async def test_details_other_status_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock, httpx.Response(400, text="bad"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_unparseable_record(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock, {"id": "x"})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_other_id_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock, {**load("video.json"), "id": 1})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    # --- downloads ---------------------------------------------------------------------------------------------

    async def test_best_smallest_and_by_id(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock)
        assert (await provider.resolve_download(VIDEO_ID, "best")).rendition.id == "9800001"
        smallest = await provider.resolve_download(VIDEO_ID, "smallest")
        assert smallest.rendition.id == "9800004"
        assert smallest.suggested_ext == "mp4"
        assert (await provider.resolve_download(VIDEO_ID, "9800002")).rendition.height == 1080

    async def test_unknown_rendition(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock)
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download(VIDEO_ID, "8k")
        assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND


# --- pure helpers ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.pexels.com/video/water-crashing-over-the-rocks-1093662/", "Water crashing over the rocks"),
        ("https://www.pexels.com/video/1093662/", None),
        ("https://www.pexels.com/video/drone-shot-1093662", "Drone shot"),
        ("https://www.pexels.com/video/a-b%C3%A9-1093662/", "A bé"),
        ("https://www.pexels.com/video/unrelated-slug/", "Unrelated slug"),
        ("https://www.pexels.com/photo/x-1093662/", None),
        (None, None),
    ],
)
def test_title_from_url(url: str | None, expected: str | None) -> None:
    assert pexels.title_from_url(url, "1093662") == expected


# --- license goldens -------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"plain", "no_user"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = PexelsProvider.__new__(PexelsProvider)
    clip = provider._clip(pexels._PexelsVideo.model_validate(case["input"]))
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_platform_license_flags() -> None:
    case = json.loads((GOLDENS / "plain.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert lic.basis is RightsBasis.PLATFORM_LICENSE
    assert lic.confidence is Confidence.SOURCE_DEFAULT
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required) == (True, True, False)
    assert lic.caveats == {Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT}
    assert lic.source_statement == pexels.SOURCE_STATEMENT
