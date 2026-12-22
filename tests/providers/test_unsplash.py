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
from openfootage.http import HttpClient, create_client
from openfootage.models import Caveat, Confidence, License, MediaType, Orientation, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS, unsplash
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch, ServerFilter
from openfootage.providers.unsplash import UnsplashProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "unsplash"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "unsplash"
TEST_KEY = "test-key-not-real-unsplash"
SEARCH_URL = "https://api.unsplash.com/search/photos"
PHOTO_ID = "Ab3dEf9GhIj"
PHOTO_URL = f"https://api.unsplash.com/photos/{PHOTO_ID}"
DOWNLOAD_URL = f"{PHOTO_URL}/download"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def search_request(offset: int = 0, size: int = 10, orientation: Orientation | None = None) -> ProviderSearch:
    return ProviderSearch(
        query="train",
        offset=offset,
        size=size,
        filters=MetadataFilters(orientation=orientation),
        deadline=time.monotonic() + 60,
        media_type=MediaType.IMAGE,
    )


def route_photo(respx_mock: respx.MockRouter, body: JsonValue | httpx.Response = None) -> tuple[respx.Route, respx.Route]:
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load("photo.json"))
    photo = respx_mock.get(PHOTO_URL).mock(return_value=response)
    track = respx_mock.get(url__startswith=DOWNLOAD_URL).mock(return_value=httpx.Response(200, json=load("download.json")))
    return photo, track


class TestUnsplashContract(ProviderContract):
    def settings(self) -> Settings:
        return Settings(unsplash_api_key=SecretStr(TEST_KEY))

    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return UnsplashProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        """A full page of 10: the three fixture photos cycled with distinct ids."""
        body = load("search_page.json")
        photos = body["results"]
        body["results"] = [{**photos[i % 3], "id": f"{photos[i % 3]['id']}{i}"} for i in range(10)]
        result: JsonValue = body
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_page.json")
        body["results"].append({"id": "a/b"})
        return body, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_photo(respx_mock)
        return PHOTO_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__startswith=SEARCH_URL).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        first, start = divmod(offset, size)
        pages = [first + 1] if start == 0 else [first + 1, first + 2]
        return [{"query": "apollo", "page": str(p), "per_page": str(size)} for p in pages]

    def error_200_fixture(self) -> JsonValue:
        # Synthetic: the documented error body is an "errors" array; any body without "results" is an error.
        return {"errors": ["Something went wrong"]}

    def assert_key_sent(self, request: httpx.Request, key: str) -> None:
        assert request.headers["Authorization"] == f"Client-ID {key}"

    def rejected_key_response(self) -> httpx.Response:
        return httpx.Response(401, json=load("error_401.json"))

    # --- info --------------------------------------------------------------------------------------------------

    def test_info(self, provider: Provider) -> None:
        info = provider.info
        assert info.id == "unsplash"
        assert info.requires_key == "OPENFOOTAGE_UNSPLASH_API_KEY"
        assert info.media_types == frozenset({MediaType.IMAGE})
        assert (info.max_page_size, info.max_offset) == (30, None)
        assert info.server_side_filters == frozenset({ServerFilter.ORIENTATION})
        assert (info.max_concurrency, info.min_interval_s) == (1, 1.0)
        assert info.download_host_suffixes == ("images.unsplash.com",)

    def test_registered(self) -> None:
        assert UnsplashProvider in BUILTIN_PROVIDERS

    # --- search ------------------------------------------------------------------------------------------------

    async def test_search_maps_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_page.json")))
        page = await provider.search(search_request(size=3))
        request = route.calls.last.request
        assert request.headers["Authorization"] == f"Client-ID {TEST_KEY}"
        assert request.headers["Accept-Version"] == "v1"
        assert request.url.params["content_filter"] == "high"
        assert "orientation" not in request.url.params
        assert (page.native_count, page.total, page.exhausted) == (3, 1342, False)
        first, second, third = page.clips
        assert first.clip_id == PHOTO_ID
        assert first.media_type is MediaType.IMAGE
        assert first.title == "Steam locomotive at the station"
        assert first.creator == "Jane Example"
        assert first.page_url == f"https://unsplash.com/photos/{PHOTO_ID}"
        assert (first.width, first.height, first.duration_s, first.date) == (6000, 4000, None, "2024-03-14")
        assert first.thumbnail_url is not None and first.thumbnail_url.startswith("https://images.unsplash.com/")
        assert first.license.id == licenses.UNSPLASH_LICENSE
        assert first.license.attribution_text.startswith('"Steam locomotive at the station" — photo by Jane Example on Unsplash')
        assert second.title == "black train on rail tracks during daytime"
        assert third.title == "Unsplash photo Tu6vWx7YzAb"
        assert third.creator == "anon_shooter"

    @pytest.mark.parametrize(("orientation", "native"), [("landscape", "landscape"), ("portrait", "portrait"), ("square", "squarish")])
    async def test_orientation_is_sent(
        self, provider: Provider, respx_mock: respx.MockRouter, orientation: Orientation, native: str
    ) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(orientation=orientation))
        assert route.calls.last.request.url.params["orientation"] == native

    async def test_page_size_is_capped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(size=50))
        assert route.calls.last.request.url.params["per_page"] == "30"

    async def test_last_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        body["total_pages"] = 1
        self.route_search(respx_mock, httpx.Response(200, json=body))
        assert (await provider.search(search_request(size=3))).exhausted

    async def test_premium_photo_is_unknown(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        body["results"][0]["premium"] = True
        body["results"][1]["plus"] = True
        page = await self.search_with(provider, respx_mock, body)
        for clip in page.clips[:2]:
            assert clip.license.id == licenses.UNKNOWN
            assert clip.license.commercial_use is None
            assert clip.license.source_statement == unsplash.PREMIUM_STATEMENT
        assert page.clips[2].license.id == licenses.UNSPLASH_LICENSE

    async def test_source_without_free_flags_is_explained(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        assert (await self.search_with(provider, respx_mock, body)).warnings == ()
        for record in body["results"]:
            record.pop("premium", None)
            record.pop("plus", None)
        fresh = self.make_provider(HttpClient(create_client(self.settings())), self.settings())
        (warning,) = (await self.search_with(fresh, respx_mock, body)).warnings
        assert (warning.code, warning.source) == (ErrorCode.LICENSE_FLAG_MISSING, "unsplash")
        assert "free" in warning.message

    async def test_without_an_explicit_free_flag_nothing_is_usable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        photo, page = load("photo.json"), load("search_page.json")
        for record in (photo, page["results"][0]):
            record.pop("premium", None)
            record.pop("plus", None)
        page["results"][1].update(premium=None, plus=None)
        route_photo(respx_mock, photo)
        details = await provider.details(PHOTO_ID)
        assert details.clip.license.id == licenses.UNKNOWN
        assert details.renditions == ()
        with pytest.raises(OpenFootageError):
            await provider.resolve_download(PHOTO_ID, "best")
        reasons = [c.unusable_reason for c in (await self.search_with(provider, respx_mock, page)).clips]
        assert reasons == [unsplash.NOT_MARKED_FREE, unsplash.NOT_MARKED_FREE, None]

    @pytest.mark.parametrize("change", [{"premium": True}, {"plus": True}, {"urls": {"raw": "https://plus.unsplash.com/premium_photo-1"}}])
    async def test_premium_photo_offers_no_files(
        self, provider: Provider, respx_mock: respx.MockRouter, change: dict[str, JsonValue]
    ) -> None:
        route_photo(respx_mock, {**load("photo.json"), **change})
        details = await provider.details(PHOTO_ID)
        assert details.clip.license.id == licenses.UNKNOWN
        assert details.renditions == ()

    async def test_bad_records_are_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        body["results"][0]["id"] = "x"
        body["results"][1] = "odd"
        body["results"][2]["urls"]["raw"] = "https://hd.unsplash.example/photo-1"
        page = await self.search_with(provider, respx_mock, body)
        assert [c.unusable_reason for c in page.clips] == ["unusable record", "unusable record", "image host not allowlisted"]

    async def test_missing_optional_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        photo = body["results"][0]
        for field in ("description", "user", "links", "width", "height", "created_at"):
            del photo[field]
        photo["urls"] = {"raw": photo["urls"]["raw"], "small": "http://images.unsplash.com/x"}
        page = await self.search_with(provider, respx_mock, body)
        clip = page.clips[0]
        assert clip.title == f"Unsplash photo {PHOTO_ID}"
        assert clip.page_url == f"https://unsplash.com/photos/{PHOTO_ID}"
        assert (clip.creator, clip.thumbnail_url, clip.width, clip.height, clip.date) == (None, None, None, None, None)

    @pytest.mark.parametrize(
        ("status", "code"), [(401, ErrorCode.API_KEY_REJECTED), (403, ErrorCode.RATE_LIMITED), (400, ErrorCode.UPSTREAM_ERROR)]
    )
    async def test_search_statuses(self, provider: Provider, respx_mock: respx.MockRouter, status: int, code: ErrorCode) -> None:
        self.route_search(respx_mock, httpx.Response(status, text="Rate Limit Exceeded"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is code

    async def test_unexpected_shape_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        with pytest.raises(OpenFootageError) as exc:
            await self.search_with(provider, respx_mock, [1, 2])
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    # --- details and downloads ---------------------------------------------------------------------------------

    async def test_details_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        photo, track = route_photo(respx_mock)
        details = await provider.details(PHOTO_ID)
        assert photo.calls.last.request.headers["Authorization"] == f"Client-ID {TEST_KEY}"
        assert not track.calls  # details alone is not a download
        assert [(r.id, r.width, r.height, r.container) for r in details.renditions] == [
            ("full", 6000, 4000, "jpg"),
            ("w3840", 3840, 2560, "jpg"),
            ("w1920", 1920, 1280, "jpg"),
        ]
        for rendition in details.renditions:
            url = httpx.URL(rendition.url)
            assert url.host == "images.unsplash.com"
            assert url.params["ixid"] == "M3w0MDAwMDB8MHwxfHNlYXJjaHwxfHx0ZXN0"
            assert url.params["fm"] == "jpg"
        assert httpx.URL(details.renditions[1].url).params["w"] == "3840"
        assert "w" not in httpx.URL(details.renditions[0].url).params

    async def test_small_photo_has_full_only(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_photo(respx_mock, {**load("photo.json"), "width": 1600, "height": None})
        details = await provider.details(PHOTO_ID)
        assert [(r.id, r.height) for r in details.renditions] == [("full", None)]

    async def test_sized_without_height(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_photo(respx_mock, {**load("photo.json"), "height": None})
        details = await provider.details(PHOTO_ID)
        assert [(r.id, r.height) for r in details.renditions] == [("full", None), ("w3840", None), ("w1920", None)]

    async def test_raw_off_host_has_no_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("photo.json")
        body["urls"]["raw"] = "https://evil.example/photo.jpg"
        route_photo(respx_mock, body)
        assert (await provider.details(PHOTO_ID)).renditions == ()

    async def test_download_triggers_tracking_every_time(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        _photo, track = route_photo(respx_mock)
        target = await provider.resolve_download(PHOTO_ID, "w1920")
        await provider.resolve_download(PHOTO_ID, "best")
        assert track.call_count == 2  # never served from the cache
        request = track.calls.last.request
        assert request.headers["Authorization"] == f"Client-ID {TEST_KEY}"
        assert request.url.params["ixid"] == "M3w0MDAwMDB8MHwxfHNlYXJjaHwxfHx0ZXN0"
        assert target.rendition.id == "w1920"
        assert target.suggested_ext == "jpg"
        # The download itself uses the photo's own URL (the guidelines: the tracking answer is not for downloads).
        assert target.url.startswith("https://images.unsplash.com/photo-1700000000001-aaaaaaaaaaaa?")

    async def test_tracking_falls_back_to_the_documented_endpoint(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("photo.json")
        body["links"]["download_location"] = "https://evil.example/track"
        _photo, track = route_photo(respx_mock, body)
        await provider.resolve_download(PHOTO_ID, "best")
        assert str(track.calls.last.request.url) == DOWNLOAD_URL

    async def test_unknown_rendition_does_not_track(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        _photo, track = route_photo(respx_mock)
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download(PHOTO_ID, "w8000")
        assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND
        assert not track.calls

    async def test_tracking_failure_blocks_the_download(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(PHOTO_URL).mock(return_value=httpx.Response(200, json=load("photo.json")))
        respx_mock.get(url__startswith=DOWNLOAD_URL).mock(return_value=httpx.Response(403, text="Rate Limit Exceeded"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download(PHOTO_ID, "best")
        assert exc.value.code is ErrorCode.RATE_LIMITED

    @pytest.mark.parametrize(
        ("response", "code"),
        [
            (httpx.Response(404, json={"errors": ["Couldn't find Photo"]}), ErrorCode.CLIP_NOT_FOUND),
            (httpx.Response(401, json={"errors": ["OAuth error"]}), ErrorCode.API_KEY_REJECTED),
            (httpx.Response(400, text="bad"), ErrorCode.UPSTREAM_ERROR),
            (httpx.Response(200, json={"id": PHOTO_ID, "width": "wide"}), ErrorCode.UPSTREAM_ERROR),
            (httpx.Response(200, json={"id": "Zz9zZz9zZz9"}), ErrorCode.CLIP_NOT_FOUND),
        ],
    )
    async def test_details_errors(
        self, provider: Provider, respx_mock: respx.MockRouter, response: httpx.Response, code: ErrorCode
    ) -> None:
        route_photo(respx_mock, response)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(PHOTO_ID)
        assert exc.value.code is code


def test_sized_url_keeps_parameters() -> None:
    url = httpx.URL(unsplash.sized_url("https://images.unsplash.com/photo-1?ixid=abc&ixlib=rb-4.0.3", 1920))
    assert dict(url.params) == {"ixid": "abc", "ixlib": "rb-4.0.3", "fm": "jpg", "q": "85", "w": "1920"}


# --- license goldens -------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"plain", "premium", "no_user"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = UnsplashProvider.__new__(UnsplashProvider)
    clip = provider._clip(unsplash._Photo.model_validate(case["input"]))
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_platform_license_flags() -> None:
    case = json.loads((GOLDENS / "plain.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert lic.basis is RightsBasis.PLATFORM_LICENSE
    assert lic.confidence is Confidence.SOURCE_DEFAULT
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required) == (True, True, True)
    assert lic.caveats == {Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT}
    assert lic.source_statement == unsplash.SOURCE_STATEMENT
