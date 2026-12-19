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
from openfootage.models import Caveat, Confidence, License, RightsBasis
from openfootage.providers import pixabay
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.providers.pixabay import PixabayProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "pixabay"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "pixabay"
API = "https://pixabay.com/api/videos/"
SEARCH_Q = r"^https://pixabay\.com/api/videos/\?(?:.*&)?q="
SEARCH_ID = r"^https://pixabay\.com/api/videos/\?(?:.*&)?id="
TEST_KEY = "test-pixabay-key-0000"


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
    assert {p.stem for p in _golden_cases()} >= {"plain", "no_large", "ai_generated"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = PixabayProvider(HttpClient(create_client(keyed_settings())), keyed_settings())
    clip = provider._clip(pixabay._PixabayHit.model_validate(case["input"]))
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_plain_golden_is_platform_license() -> None:
    case = json.loads((GOLDENS / "plain.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert lic.basis is RightsBasis.PLATFORM_LICENSE
    assert lic.confidence is Confidence.SOURCE_DEFAULT
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required, lic.share_alike) == (True, True, False, False)
    assert lic.caveats == {Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT}
    assert lic.attribution_text.startswith('"Golden waves washing ashore" — courtesy outlinez, via Pixabay (Pixabay Content License).')
