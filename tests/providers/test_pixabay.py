import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import JsonValue, SecretStr

from openfootage import licenses
from openfootage.cache import TTLCache
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, create_client
from openfootage.models import Caveat, Confidence, License, MediaType, Orientation, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS, pixabay
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch, ServerFilter, validate_clip_id
from openfootage.providers.pixabay import PixabayProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "pixabay"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "pixabay"
API = "https://pixabay.com/api/videos/"
SEARCH_Q = r"^https://pixabay\.com/api/videos/\?(?:.*&)?q="
SEARCH_ID = r"^https://pixabay\.com/api/videos/\?(?:.*&)?id="
IMAGE_SEARCH_Q = r"^https://pixabay\.com/api/\?(?:.*&)?q="
IMAGE_ID = r"^https://pixabay\.com/api/\?(?:.*&)?id="
TEST_KEY = "test-pixabay-key-0000"
IMAGE_ID_2372461 = "image-2372461"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def keyed_settings() -> Settings:
    return Settings(pixabay_api_key=SecretStr(TEST_KEY))


async def _no_sleep(_seconds: float) -> None:
    return None


def search_request(query: str = "ocean", offset: int = 0, size: int = 10, min_height: int | None = None) -> ProviderSearch:
    return ProviderSearch(
        query=query, offset=offset, size=size, filters=MetadataFilters(min_height=min_height), deadline=time.monotonic() + 60
    )


def image_request(
    query: str = "lighthouse",
    offset: int = 0,
    size: int = 10,
    *,
    min_width: int | None = None,
    min_height: int | None = None,
    orientation: Orientation | None = None,
) -> ProviderSearch:
    return ProviderSearch(
        query=query,
        offset=offset,
        size=size,
        filters=MetadataFilters(min_width=min_width, min_height=min_height, orientation=orientation),
        deadline=time.monotonic() + 60,
        media_type=MediaType.IMAGE,
    )


def route_image_details(respx_mock: respx.MockRouter, body: JsonValue | httpx.Response = None) -> respx.Route:
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load("image_details_2372461.json"))
    return respx_mock.get(url__regex=IMAGE_ID).mock(return_value=response)


def hits_page(count: int, *, total_hits: int = 500, first_id: int = 1000) -> dict[str, Any]:
    """A search body with ``count`` copies of the first recorded hit under consecutive ids."""
    template = load("search_ocean_waves.json")["hits"][0]
    hits = [{**template, "id": first_id + i, "pageURL": f"https://pixabay.com/videos/id-{first_id + i}/"} for i in range(count)]
    return {"total": 17966, "totalHits": total_hits, "hits": hits}


class TestPixabayContract(ProviderContract):
    def settings(self) -> Settings:
        return keyed_settings()

    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return PixabayProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_ocean_waves.json")
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_ocean_waves.json")
        body["hits"].append({"id": "../etc/passwd", "videos": {}})
        return body, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_4006.json"))
        return "4006"

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__regex=SEARCH_Q).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        # The recorded page holds 3 hits, short of ``size``, so the provider rightly stops after the first page;
        # test_search_paging_across_two_native_pages covers the second request.
        return [{"q": "apollo", "page": str(offset // size + 1), "per_page": str(size), "safesearch": "true"}]

    def error_200_fixture(self) -> JsonValue:
        # Synthetic: Pixabay was not seen serving errors with HTTP 200, but a body without "hits" is treated as one.
        return {"error": "temporarily unavailable"}

    def deep_paging_response(self) -> httpx.Response:
        return httpx.Response(400, text=text("error_400_page_out_of_range.txt"))

    def rejected_key_response(self) -> httpx.Response:
        return httpx.Response(400, text=text("error_400_bad_key.txt"), headers={"Content-Type": "text/plain"})

    def image_search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_lighthouse_images.json")
        return result

    def route_image_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__regex=IMAGE_SEARCH_Q).mock(return_value=response)

    def image_details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_image_details(respx_mock)
        return IMAGE_ID_2372461

    # --- info --------------------------------------------------------------------------------------------------

    def test_info_declares_both_lanes(self, provider: Provider) -> None:
        info = provider.info
        assert info.media_types == frozenset({MediaType.VIDEO, MediaType.IMAGE})
        assert info.download_host_suffixes == ("cdn.pixabay.com", "pixabay.com")
        assert info.server_side_filters == frozenset({ServerFilter.MIN_HEIGHT, ServerFilter.MIN_WIDTH, ServerFilter.ORIENTATION})

    def test_registered(self) -> None:
        assert PixabayProvider in BUILTIN_PROVIDERS

    # --- search ------------------------------------------------------------------------------------------------

    async def test_search_maps_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        assert page.native_count == 3
        assert page.total == 500
        assert page.exhausted  # 3 hits for per_page=10: a short page
        clip = page.clips[0]
        assert clip.clip_id == "4006"
        assert clip.title == "Golden waves washing ashore"
        assert clip.description == "Golden sunlight reflects on gentle waves washing over a sandy beach."
        assert clip.duration_s == 40
        assert (clip.width, clip.height) == (1920, 1080)
        assert clip.thumbnail_url == "https://cdn.pixabay.com/video/2016/07/26/4006-176282263_medium.jpg"
        assert clip.page_url == "https://pixabay.com/videos/id-4006/"
        assert clip.creator == "outlinez"
        assert clip.date == "2016-07-26"
        assert clip.license.id == licenses.PIXABAY_LICENSE
        assert clip.media_type is MediaType.VIDEO
        assert page.clips[1].title == "Crashing ocean wave"
        assert page.clips[2].height == 2160

    async def test_search_paging_across_two_native_pages(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(
            respx_mock,
            httpx.Response(200),
        )
        route.side_effect = lambda request: httpx.Response(
            200, json=hits_page(10, first_id=1000 + 10 * (int(request.url.params["page"]) - 1))
        )
        page = await provider.search(search_request(offset=13, size=10))
        assert [c.request.url.params["page"] for c in route.calls] == ["2", "3"]
        assert [c.clip_id for c in page.clips] == [str(i) for i in range(1013, 1023)]
        assert page.native_count == 10
        assert page.exhausted is False

    async def test_title_falls_back_to_tags_then_id(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_ocean_waves.json")
        del body["hits"][0]["heading"]
        body["hits"][1]["heading"] = " Video "
        body["hits"][1]["tags"] = ""
        page = await self.search_with(provider, respx_mock, body)
        assert page.clips[0].title == "Sea, Wave, Golden"
        assert page.clips[1].title == "Pixabay video 283533"

    async def test_sends_key_safesearch_and_min_height(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(min_height=1080))
        params = route.calls.last.request.url.params
        assert params["key"] == TEST_KEY
        assert params["safesearch"] == "true"
        assert params["min_height"] == "1080"

    async def test_long_query_truncated_at_word_boundary(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(query=" ".join(["ocean"] * 30)))
        sent = route.calls.last.request.url.params["q"]
        assert len(sent) <= 100
        assert sent == " ".join(["ocean"] * 16)

    def test_truncate_query_without_spaces(self) -> None:
        assert pixabay.truncate_query("x" * 150) == "x" * 100
        assert pixabay.truncate_query("short query") == "short query"

    async def test_page_size_is_capped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(size=500))
        assert route.calls.last.request.url.params["per_page"] == "200"

    async def test_small_window_requests_minimum_and_trims(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        page = await provider.search(search_request(size=1))
        assert route.calls.last.request.url.params["per_page"] == "3"
        assert [c.clip_id for c in page.clips] == ["4006"]
        assert page.native_count == 1
        assert page.exhausted is False

    async def test_small_window_short_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_ocean_waves.json")
        body["hits"] = body["hits"][:1]
        body["totalHits"] = 1
        self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(size=2))
        assert page.native_count == 1
        assert page.exhausted

    async def test_window_reaching_total_hits_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(200, json=hits_page(10, total_hits=20)))
        page = await provider.search(search_request(offset=10, size=10))
        assert page.exhausted
        assert page.warnings == ()

    async def test_result_cap_trims_and_warns(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        # Pixabay serves page 3 of 200 (positions 400-599) although only 500 hits are reachable; keep 400-499.
        route = self.route_search(respx_mock, httpx.Response(200, json=hits_page(200)))
        page = await provider.search(search_request(offset=400, size=200))
        assert [c.request.url.params["page"] for c in route.calls] == ["3"]
        assert page.native_count == len(page.clips) == 100
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_beyond_cap_is_not_requested(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        page = await provider.search(search_request(offset=500, size=10))
        assert not route.called
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_bad_records_are_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_ocean_waves.json")
        body["hits"][0]["id"] = 0
        body["hits"][1] = "not a record"
        page = await self.search_with(provider, respx_mock, body)
        assert [bool(c.unusable_reason) for c in page.clips] == [True, True, False]

    async def test_record_without_renditions_is_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_ocean_waves.json")
        body["hits"][0]["videos"] = {}
        page = await self.search_with(provider, respx_mock, body)
        assert page.clips[0].unusable_reason == "no downloadable rendition"
        assert page.clips[0].height is None

    async def test_unexpected_shape_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        with pytest.raises(OpenFootageError) as exc:
            await self.search_with(provider, respx_mock, [1, 2, 3])
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    @pytest.mark.parametrize("status", [401, 403])
    async def test_auth_statuses_reject_key(self, provider: Provider, respx_mock: respx.MockRouter, status: int) -> None:
        self.route_search(respx_mock, httpx.Response(status, text="forbidden"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    async def test_429_is_rate_limited(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(429, text="[ERROR 429] Too many requests", headers={"Retry-After": "60"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.RATE_LIMITED

    async def test_responses_cached_for_24_hours(self, respx_mock: respx.MockRouter) -> None:
        now = [0.0]
        cache: TTLCache[str, bytes] = TTLCache(ttl_s=600, max_bytes=1024**2, size_of=len, clock=lambda: now[0])
        settings = keyed_settings()
        provider = PixabayProvider(HttpClient(create_client(settings), cache=cache, sleep=_no_sleep), settings)
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        await provider.search(search_request())
        now[0] = 3600.0
        await provider.search(search_request())
        assert route.call_count == 1
        now[0] = 86_401.0
        await provider.search(search_request())
        assert route.call_count == 2

    # --- images ------------------------------------------------------------------------------------------------

    async def test_image_search_maps_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_image_search(respx_mock, httpx.Response(200, json=load("search_lighthouse_images.json")))
        page = await provider.search(image_request(size=3))
        params = route.calls.last.request.url.params
        assert (params["q"], params["page"], params["per_page"], params["safesearch"]) == ("lighthouse", "1", "3", "true")
        assert "image_type" not in params  # all types: photos, illustrations and vectors
        assert page.native_count == 3
        assert page.total == 500
        clip = page.clips[0]
        assert clip.clip_id == "image-2372461"
        assert clip.media_type is MediaType.IMAGE
        assert clip.duration_s is None
        assert clip.title == "Lighthouse at sunset by the sea"
        assert clip.description == "Lighthouse at sunset by a rocky shore and calm sea."
        assert (clip.width, clip.height) == (1280, 821)  # the largest rendition the API serves, not the original
        assert clip.thumbnail_url == "https://cdn.pixabay.com/photo/2017/06/04/23/17/lighthouse-2372461_150.jpg"
        assert clip.page_url == "https://pixabay.com/photos/lighthouse-sea-sunset-evening-2372461/"
        assert clip.creator == "PIRO4D"
        assert clip.date == "2017-06-04"
        assert clip.license.id == licenses.PIXABAY_LICENSE
        assert Caveat.AI_GENERATED not in clip.license.caveats
        assert page.clips[1].title == "Old Point Loma Lighthouse in San Diego"

    async def test_image_search_sends_filters(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_image_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(image_request(min_width=1920, min_height=1080, orientation="landscape"))
        params = route.calls.last.request.url.params
        assert (params["min_width"], params["min_height"], params["orientation"]) == ("1920", "1080", "horizontal")
        assert params["key"] == TEST_KEY
        await provider.search(image_request(orientation="portrait"))
        assert route.calls.last.request.url.params["orientation"] == "vertical"
        await provider.search(image_request(orientation="square"))
        assert "orientation" not in route.calls.last.request.url.params  # no upstream square filter

    async def test_video_search_does_not_send_image_filters(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        request = search_request().model_copy(update={"filters": MetadataFilters(min_width=1920, orientation="portrait")})
        await provider.search(request)
        params = route.calls.last.request.url.params
        assert "min_width" not in params
        assert "orientation" not in params

    async def test_image_ai_generated_flag_is_a_caveat(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_image_search(respx_mock, httpx.Response(200, json=load("search_lighthouse_vectors.json")))
        page = await provider.search(image_request(size=3))
        flags = [Caveat.AI_GENERATED in c.license.caveats for c in page.clips]
        assert flags == [False, True, True]
        ai = page.clips[1].license
        assert ai.commercial_use is True  # a disclosure, not a rights limit
        assert ai.source_statement is not None and ai.source_statement.endswith("Pixabay marks this image as AI-generated.")
        assert page.clips[0].title == "Lighthouse on a rocky coast"
        assert page.clips[1].title == "Red lighthouse by the sea"

    async def test_video_ai_generated_flag_is_a_caveat(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_ocean_waves.json")
        body["hits"][0]["isAiGenerated"] = True
        page = await self.search_with(provider, respx_mock, body)
        assert Caveat.AI_GENERATED in page.clips[0].license.caveats
        assert Caveat.AI_GENERATED not in page.clips[1].license.caveats

    async def test_image_title_falls_back_to_tags_then_id(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_lighthouse_images.json")
        del body["hits"][0]["heading"]
        body["hits"][1]["heading"] = ", Illustration"
        body["hits"][1]["tags"] = ""
        self.route_image_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(image_request(size=3))
        assert page.clips[0].title == "Lighthouse, Sea, Ocean"
        assert page.clips[1].title == "Pixabay image 5454155"

    async def test_image_without_usable_urls_is_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_lighthouse_images.json")
        body["hits"][0]["largeImageURL"] = "https://evil.example/x_1280.jpg"
        body["hits"][0]["webformatURL"] = "http://pixabay.com/get/x_640.jpg"
        body["hits"][1]["largeImageURL"] = "https://pixabay.com/get/x_1280.exe"
        del body["hits"][1]["webformatURL"]
        body["hits"][2]["id"] = 0
        self.route_image_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(image_request(size=3))
        assert [c.unusable_reason for c in page.clips] == ["no downloadable rendition", "no downloadable rendition", "unusable record"]
        assert page.clips[0].clip_id == "image-2372461"
        assert page.clips[0].media_type is MediaType.IMAGE

    async def test_image_paging_cap_applies(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_image_search(respx_mock, httpx.Response(200, json=self.image_search_fixture()))
        page = await provider.search(image_request(offset=500))
        assert not route.called
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_image_details_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_image_details(respx_mock)
        details = await provider.details(IMAGE_ID_2372461)
        assert route.calls.last.request.url.params["id"] == "2372461"
        assert details.clip.media_type is MediaType.IMAGE
        assert [r.id for r in details.renditions] == ["large", "web"]
        large, web = details.renditions
        assert (large.width, large.height, large.container, large.bytes) == (1280, 821, "jpg", None)
        assert (web.width, web.height, web.container) == (640, 410, "jpg")
        assert large.url.startswith("https://pixabay.com/get/") and large.url.endswith("_1280.jpg")
        assert (await provider.resolve_download(IMAGE_ID_2372461, "best")).rendition.id == "large"
        target = await provider.resolve_download(IMAGE_ID_2372461, "smallest")
        assert (target.rendition.id, target.suggested_ext) == ("web", "jpg")

    async def test_image_details_small_original_is_not_upscaled(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("image_details_2372461.json")
        body["hits"][0].update(imageWidth=900, imageHeight=600)
        route_image_details(respx_mock, body)
        details = await provider.details(IMAGE_ID_2372461)
        assert (details.renditions[0].width, details.renditions[0].height) == (900, 600)

    async def test_image_details_unknown_original_size(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("image_details_2372461.json")
        del body["hits"][0]["imageWidth"]
        route_image_details(respx_mock, body)
        details = await provider.details(IMAGE_ID_2372461)
        assert (details.renditions[0].width, details.renditions[0].height) == (None, None)
        assert (details.renditions[1].width, details.renditions[1].height) == (640, 410)

    async def test_image_png_rendition_container(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_lighthouse_vectors.json")
        body["hits"] = body["hits"][:1]
        route_image_details(respx_mock, body)
        details = await provider.details("image-9920690")
        assert [r.container for r in details.renditions] == ["png", "png"]

    async def test_image_details_unknown_id_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        # Live: the image API answers an unknown id with HTTP 400 "[ERROR 400] Image #<id> does not exist."
        route_image_details(respx_mock, httpx.Response(400, text=text("error_400_no_image.txt")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("image-999999999")
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_image_details_404_or_other_id_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_image_details(respx_mock, httpx.Response(404, text="not found"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(IMAGE_ID_2372461)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND
        route.mock(return_value=httpx.Response(200, json=load("image_details_2372461.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("image-2372462")
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    @pytest.mark.parametrize("status", [401, 403])
    async def test_image_details_auth_statuses_reject_key(self, provider: Provider, respx_mock: respx.MockRouter, status: int) -> None:
        route_image_details(respx_mock, httpx.Response(status, text="forbidden"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(IMAGE_ID_2372461)
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    async def test_image_details_server_error_propagates(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image_details(respx_mock, httpx.Response(500))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(IMAGE_ID_2372461)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_image_details_bad_key_is_not_a_missing_image(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image_details(respx_mock, httpx.Response(400, text=text("error_400_bad_key.txt")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(IMAGE_ID_2372461)
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    async def test_image_details_other_400_is_an_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image_details(respx_mock, httpx.Response(400, text='[ERROR 400] "id" is out of valid range.'))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(IMAGE_ID_2372461)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_image_download_refreshes_a_cached_expired_url(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        old = load("image_details_2372461.json")
        new = json.loads(json.dumps(old).replace("/get/", "/get/fresh-"))
        assert new != old
        route = route_image_details(respx_mock, httpx.Response(200, json=old))
        cached = await provider.details(IMAGE_ID_2372461)
        route.respond(200, json=new)
        assert (await provider.details(IMAGE_ID_2372461)) == cached
        target = await provider.resolve_download(IMAGE_ID_2372461, "best")
        assert "/get/fresh-" in target.url
        assert route.call_count == 2
        # The new answer replaces the cached one.
        assert "/get/fresh-" in (await provider.details(IMAGE_ID_2372461)).renditions[0].url
        assert route.call_count == 2

    async def test_video_download_uses_the_cached_details(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clip_id = self.details_fixture(respx_mock)
        await provider.details(clip_id)
        await provider.resolve_download(clip_id, "best")
        assert len(respx_mock.calls) == 1

    async def test_video_id_does_not_hit_image_api(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        video = respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_4006.json"))
        image = route_image_details(respx_mock)
        assert (await provider.details("4006")).clip.media_type is MediaType.VIDEO
        assert (await provider.details(IMAGE_ID_2372461)).clip.media_type is MediaType.IMAGE
        assert (video.call_count, image.call_count) == (1, 1)

    def test_image_clip_ids_are_valid(self) -> None:
        info = PixabayProvider.info
        assert validate_clip_id(info, "image-2372461") == "image-2372461"
        for bad in ("image-0", "image-", "photo-1", "image-1x"):
            with pytest.raises(OpenFootageError):
                validate_clip_id(info, bad)

    # --- details -----------------------------------------------------------------------------------------------

    async def test_details_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_4006.json"))
        details = await provider.details("4006")
        assert route.calls.last.request.url.params["id"] == "4006"
        assert [r.id for r in details.renditions] == ["large", "medium", "small", "tiny"]
        large = details.renditions[0]
        assert (large.width, large.height, large.bytes, large.container) == (1920, 1080, 32514692, "mp4")
        assert all(r.url.startswith("https://cdn.pixabay.com/video/") for r in details.renditions)

    async def test_details_skips_empty_and_foreign_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("details_4006.json")
        videos = body["hits"][0]["videos"]
        videos["large"] = {"url": "", "width": 0, "height": 0, "size": 0, "thumbnail": ""}
        videos["small"]["url"] = "http://cdn.pixabay.com/insecure.mp4"
        videos["tiny"]["url"] = "https://evil.example/tiny.mp4"
        respx_mock.get(url__regex=SEARCH_ID).respond(200, json=body)
        details = await provider.details("4006")
        assert [r.id for r in details.renditions] == ["medium"]
        assert details.clip.height == 720
        target = await provider.resolve_download("4006", "best")
        assert target.rendition.id == "medium"
        assert target.suggested_ext == "mp4"

    async def test_resolve_smallest_prefers_fewest_bytes(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_4006.json"))
        assert (await provider.resolve_download("4006", "smallest")).rendition.id == "tiny"
        assert (await provider.resolve_download("4006", "best")).rendition.id == "large"
        assert (await provider.resolve_download("4006", "small")).rendition.id == "small"

    async def test_details_unknown_id_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(url__regex=SEARCH_ID).respond(404, text=text("error_404_no_video.txt"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("999999999")
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_empty_hits_or_other_id_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("search_empty.json"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("4006")
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND
        route.respond(200, json=load("details_4006.json"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("4007")
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_bad_key(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(url__regex=SEARCH_ID).respond(400, text=text("error_400_bad_key.txt"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("4006")
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    async def test_details_server_error_propagates(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(url__regex=SEARCH_ID).respond(500)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("4006")
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR


# --- license goldens -------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"plain", "no_large", "ai_generated", "image_plain", "image_ai_generated"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = PixabayProvider(HttpClient(create_client(keyed_settings())), keyed_settings())
    media_type = MediaType(case.get("media_type", "video"))
    clip = provider._clip(pixabay._PixabayHit.model_validate(case["input"]), media_type)
    assert clip.media_type is media_type
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_plain_golden_is_platform_license() -> None:
    case = json.loads((GOLDENS / "plain.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert lic.basis is RightsBasis.PLATFORM_LICENSE
    assert lic.confidence is Confidence.SOURCE_DEFAULT
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required, lic.share_alike) == (True, True, False, False)
    assert lic.caveats == {Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT}
    assert lic.attribution_text.startswith('"Golden waves washing ashore" — courtesy outlinez, via Pixabay (Pixabay Content License).')


@pytest.mark.parametrize("name", ["ai_generated", "image_ai_generated"])
def test_ai_goldens_carry_the_disclosure_caveat_without_downgrade(name: str) -> None:
    case = json.loads((GOLDENS / f"{name}.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert Caveat.AI_GENERATED in lic.caveats
    assert (lic.commercial_use, lic.confidence) == (True, Confidence.SOURCE_DEFAULT)
