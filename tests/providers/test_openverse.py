import json
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
import respx
from pydantic import JsonValue, SecretStr

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, create_client
from openfootage.models import Confidence, License, MediaType, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS, openverse
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch, ServerFilter
from openfootage.providers.openverse import OpenverseProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "openverse"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "openverse"
TEST_CLIENT_ID = "test-client-id-not-real-openverse"
TEST_SECRET = "test-secret-not-real-openverse"
TEST_TOKEN = "test-token-not-real-openverse"
IMAGES_URL = "https://api.openverse.org/v1/images/"
TOKEN_URL = "https://api.openverse.org/v1/auth_tokens/token/"
IMAGE_ID = "e7ce452b-5f8e-461c-9277-ace5c9954a9a"
IMAGE_URL = f"{IMAGES_URL}{IMAGE_ID}/"


async def _no_sleep(_seconds: float) -> None:
    return None


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def settings() -> Settings:
    return Settings(openverse_client_id=SecretStr(TEST_CLIENT_ID), openverse_client_secret=SecretStr(TEST_SECRET))


def search_request(offset: int = 0, size: int = 10, *, commercial_only: bool = False) -> ProviderSearch:
    return ProviderSearch(
        query="locomotive",
        offset=offset,
        size=size,
        filters=MetadataFilters(),
        deadline=time.monotonic() + 60,
        media_type=MediaType.IMAGE,
        commercial_only=commercial_only,
    )


def route_token(respx_mock: respx.MockRouter, response: httpx.Response | None = None) -> respx.Route:
    body = {"access_token": TEST_TOKEN, "scope": "read write", "expires_in": 36000, "token_type": "Bearer"}
    return respx_mock.post(TOKEN_URL).mock(return_value=response or httpx.Response(200, json=body))


def route_image(respx_mock: respx.MockRouter, body: JsonValue | httpx.Response = None) -> respx.Route:
    route_token(respx_mock)
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load("image_flickr.json"))
    return respx_mock.get(IMAGE_URL).mock(return_value=response)


class TestOpenverseContract(ProviderContract):
    def settings(self) -> Settings:
        return settings()

    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return OpenverseProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        """A full page of 10: the recorded Flickr and museum results with distinct ids (paging tests need a full page)."""
        results = load("search_locomotive.json")["results"] + load("search_clock_museums.json")["results"]
        body = load("search_locomotive.json")
        body["results"] = [{**r, "id": f"{r['id'][:-2]}{i:02d}"} for i, r in enumerate((results * 2)[:10])]
        body["page_size"] = 10
        result: JsonValue = body
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_locomotive.json")
        body["results"].append({"id": "../etc", "url": 5})
        return body, 6

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_image(respx_mock)
        return IMAGE_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        route_token(respx_mock)
        return respx_mock.get(IMAGES_URL).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        first, start = divmod(offset, size)
        pages = [first + 1] if start == 0 else [first + 1, first + 2]
        return [{"q": "apollo", "page": str(p), "page_size": str(size)} for p in pages]

    def error_200_fixture(self) -> JsonValue:
        # Synthetic: any 200 body without a "results" list is treated as an error.
        return {"detail": "Something went wrong"}

    def deep_paging_response(self) -> httpx.Response:
        # Never requested: the provider stops at the documented anonymous depth of 240 itself.
        return httpx.Response(400, json={"detail": "Pagination depth may not exceed 240 for anonymous requests."})

    def assert_key_sent(self, request: httpx.Request, key: str) -> None:
        if request.url == TOKEN_URL:
            form = parse_qs(request.content.decode())
            assert form == {"grant_type": ["client_credentials"], "client_id": [TEST_CLIENT_ID], "client_secret": [key]}
        else:
            assert request.headers["Authorization"] == f"Bearer {TEST_TOKEN}"

    def extra_secrets(self) -> tuple[str, ...]:
        return (TEST_CLIENT_ID, TEST_TOKEN)

    # --- info --------------------------------------------------------------------------------------------------

    def test_info(self, provider: Provider) -> None:
        info = provider.info
        assert info.id == "openverse"
        assert info.requires_key == "OPENFOOTAGE_OPENVERSE_CLIENT_SECRET"
        assert info.media_types == frozenset({MediaType.IMAGE})
        assert (info.max_page_size, info.max_offset) == (20, 240)
        assert info.server_side_filters == frozenset({ServerFilter.LICENSE})
        assert (info.max_concurrency, info.min_interval_s) == (1, 1.0)
        assert info.download_host_suffixes == ("live.staticflickr.com", "d1lfxha3ugu3d4.cloudfront.net")

    def test_registered(self) -> None:
        assert OpenverseProvider in BUILTIN_PROVIDERS

    def test_repr_hides_credentials(self, provider: Provider) -> None:
        assert repr(provider) == "OpenverseProvider(client=set)"

    # --- auth ----------------------------------------------------------------------------------------------------

    async def test_missing_client_id_names_its_variable(self, respx_mock: respx.MockRouter) -> None:
        only_secret = Settings(openverse_client_secret=SecretStr(TEST_SECRET))
        provider = OpenverseProvider(HttpClient(create_client(only_secret), sleep=_no_sleep), only_secret)
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.MISSING_API_KEY
        assert exc.value.context.get("env_var") == "OPENFOOTAGE_OPENVERSE_CLIENT_ID"
        assert not respx_mock.calls

    async def test_token_is_cached_until_it_nearly_expires(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        token = route_token(respx_mock)
        respx_mock.get(IMAGES_URL).mock(return_value=httpx.Response(200, json=load("search_empty.json")))
        assert isinstance(provider, OpenverseProvider)
        now = [1000.0]
        provider._clock = lambda: now[0]
        await provider.search(search_request())
        await provider.search(search_request(offset=20))
        assert token.call_count == 1
        now[0] += 36000 - 61
        await provider.search(search_request(offset=40))
        assert token.call_count == 1
        now[0] += 2
        await provider.search(search_request(offset=60))
        assert token.call_count == 2
        sent = token.calls.last.request
        assert sent.headers["Content-Type"] == "application/x-www-form-urlencoded"

    async def test_token_without_lifetime_uses_default(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        token = route_token(respx_mock, httpx.Response(200, json={"access_token": TEST_TOKEN}))
        respx_mock.get(IMAGES_URL).mock(return_value=httpx.Response(200, json=load("search_empty.json")))
        assert isinstance(provider, OpenverseProvider)
        provider._clock = lambda: 0.0
        await provider.search(search_request())
        assert provider._token_expiry == openverse.DEFAULT_TOKEN_LIFETIME_S - openverse.TOKEN_MARGIN_S
        assert token.call_count == 1

    async def test_401_renews_the_token_once(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        token = route_token(respx_mock)
        search = respx_mock.get(IMAGES_URL).mock(
            side_effect=[httpx.Response(401, json={"detail": "expired"}), httpx.Response(200, json=load("search_locomotive.json"))]
        )
        page = await provider.search(search_request(size=5))
        assert page.native_count == 5
        assert token.call_count == 2
        assert search.call_count == 2

    @pytest.mark.parametrize("status", [400, 401, 403])
    async def test_token_endpoint_rejection_is_rejected_key(self, provider: Provider, respx_mock: respx.MockRouter, status: int) -> None:
        route_token(respx_mock, httpx.Response(status, json={"error": "invalid_client"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.API_KEY_REJECTED
        assert exc.value.context.get("env_var") == "OPENFOOTAGE_OPENVERSE_CLIENT_SECRET"

    async def test_token_endpoint_other_status_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_token(respx_mock, httpx.Response(418, text="teapot"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_token_body_without_token_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_token(respx_mock, httpx.Response(200, json={"error": "nope"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    # --- search ------------------------------------------------------------------------------------------------

    async def test_search_maps_recorded_flickr_results(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_locomotive.json")))
        page = await provider.search(search_request(size=5))
        params = route.calls.last.request.url.params
        assert params["q"] == "locomotive"
        assert (params["page"], params["page_size"], params["mature"]) == ("1", "5", "false")
        assert params["excluded_source"] == "wikimedia,sketchfab,thingiverse"
        assert "license_type" not in params
        assert page.total == 240
        assert page.exhausted is False
        first = page.clips[0]
        assert first.clip_id == IMAGE_ID
        assert first.media_type is MediaType.IMAGE
        assert first.title == "Train Wreck, Steam Locomotives"
        assert first.creator == "born1945"
        assert first.page_url == "https://www.flickr.com/photos/12567713@N00/44514845"
        assert (first.width, first.height, first.duration_s) == (1024, 705, None)
        assert first.thumbnail_url == f"https://api.openverse.org/v1/images/{IMAGE_ID}/thumb/"
        assert first.license.id == "CC-BY-2.0"
        assert first.license.confidence is Confidence.UPLOADER_ASSERTED
        ids = [c.license.id for c in page.clips]
        assert ids == ["CC-BY-2.0", "CC-BY-SA-2.0", "CC-BY-NC-2.0", "CC-BY-NC-ND-2.0", "CC-BY-NC-ND-2.0"]
        assert page.clips[2].license.commercial_use is False
        assert page.clips[3].license.derivatives_allowed is False
        assert (page.clips[4].width, page.clips[4].height) == (500, 330)

    async def test_museum_results_are_collection_default(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(200, json=load("search_clock_museums.json")))
        page = await provider.search(search_request(size=3))
        assert all(c.unusable_reason is None for c in page.clips)
        clip = page.clips[0]
        assert clip.license.confidence is Confidence.COLLECTION_DEFAULT
        assert clip.license.id == "CC-BY-3.0"
        assert clip.page_url == "https://www.brooklynmuseum.org/opencollection/objects/164772"

    async def test_commercial_only_filters_upstream(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(commercial_only=True))
        assert route.calls.last.request.url.params["license_type"] == "commercial"

    async def test_page_size_is_capped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(size=50))
        assert route.calls.last.request.url.params["page_size"] == "20"

    async def test_last_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_locomotive.json")
        body["page_count"] = 1
        self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(size=5))
        assert page.exhausted

    async def test_depth_cap_is_never_requested(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_locomotive.json")))
        page = await provider.search(search_request(offset=240))
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]
        assert not route.calls

    async def test_window_crossing_the_cap_stops_there(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_locomotive.json")
        body["results"] = (body["results"] * 2)[:10]
        body["page_count"] = 100
        route = self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(offset=235, size=10))
        assert route.call_count == 1
        assert route.calls.last.request.url.params["page"] == "24"
        assert page.native_count == 5
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_depth_error_body_is_a_deep_paging_warning(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, self.deep_paging_response())
        page = await provider.search(search_request(offset=100))
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_other_400_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(400, json={"q": ["too long"]}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_403_is_rejected(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(403, json={"detail": "forbidden"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    async def test_429_is_rate_limited(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(429, headers={"Retry-After": "3600"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.RATE_LIMITED

    async def test_unsafe_records_are_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_locomotive.json")
        results = body["results"]
        results[0]["mature"] = True
        results[1]["url"] = "https://farm1.static.example.com/x.jpg"
        results[2]["url"] = "http://live.staticflickr.com/x.jpg"
        results[3] = "odd"
        results[4]["id"] = "NOT-A-UUID"
        page = await self.search_with(provider, respx_mock, body)
        assert [c.unusable_reason for c in page.clips] == [
            "mature content",
            "image host not allowlisted",
            "image host not allowlisted",
            "unusable record",
            "unusable record",
        ]

    async def test_missing_optional_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_locomotive.json")
        record = body["results"][0]
        for field in ("title", "creator", "foreign_landing_url", "thumbnail", "width", "height", "attribution"):
            del record[field]
        page = await self.search_with(provider, respx_mock, body)
        clip = page.clips[0]
        assert clip.title == f"Openverse image {IMAGE_ID}"
        assert clip.page_url == f"https://openverse.org/image/{IMAGE_ID}"
        assert (clip.creator, clip.thumbnail_url, clip.width, clip.height) == (None, None, None, None)
        assert clip.license.source_statement is None
        assert clip.license.attribution_text.startswith(f'"Openverse image {IMAGE_ID}" is licensed under CC BY 2.0')

    async def test_unexpected_shape_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        with pytest.raises(OpenFootageError) as exc:
            await self.search_with(provider, respx_mock, [1, 2])
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    # --- details -----------------------------------------------------------------------------------------------

    async def test_details_single_rendition(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_image(respx_mock)
        details = await provider.details(IMAGE_ID)
        assert route.calls.last.request.headers["Authorization"] == f"Bearer {TEST_TOKEN}"
        assert details.clip.media_type is MediaType.IMAGE
        (rendition,) = details.renditions
        assert rendition.id == "image"
        assert rendition.url == "https://live.staticflickr.com/33/44514845_572eb5d38a_b.jpg"
        assert (rendition.container, rendition.width, rendition.height, rendition.bytes) == ("jpg", 1024, 705, None)
        target = await provider.resolve_download(IMAGE_ID, "best")
        assert target.suggested_ext == "jpg"

    @pytest.mark.parametrize(
        ("filetype", "url", "container"),
        [
            ("png", "https://live.staticflickr.com/1/x", "png"),
            ("JPEG", "https://live.staticflickr.com/1/x", "jpg"),
            (None, "https://live.staticflickr.com/1/x.TIFF", "tif"),
            (None, "https://live.staticflickr.com/1/x", None),
            ("bmp", "https://live.staticflickr.com/1/x.bmp", None),
            ("jpg", "https://elsewhere.example/1/x.jpg", None),
        ],
    )
    async def test_details_container(
        self, provider: Provider, respx_mock: respx.MockRouter, filetype: str | None, url: str, container: str | None
    ) -> None:
        route_image(respx_mock, {**load("image_flickr.json"), "filetype": filetype, "url": url, "filesize": 1234})
        details = await provider.details(IMAGE_ID)
        assert [r.container for r in details.renditions] == ([container] if container else [])
        if container:
            assert details.renditions[0].bytes == 1234

    async def test_details_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image(respx_mock, httpx.Response(404, json={"detail": "Not found."}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(IMAGE_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    @pytest.mark.parametrize("change", [{"id": "00000000-0000-0000-0000-000000000000"}, {"mature": True}])
    async def test_details_other_or_mature_record_is_not_found(
        self, provider: Provider, respx_mock: respx.MockRouter, change: dict[str, Any]
    ) -> None:
        route_image(respx_mock, {**load("image_flickr.json"), **change})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(IMAGE_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_unparseable_record(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image(respx_mock, {"id": IMAGE_ID, "width": "wide"})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(IMAGE_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_server_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image(respx_mock, httpx.Response(400, text="bad"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(IMAGE_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR


# --- pure helpers ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "version", "url", "expected"),
    [
        ("by", "2.0", "https://creativecommons.org/licenses/by/2.0/", ("CC-BY-2.0", RightsBasis.CC_LICENSE, "2.0")),
        ("by-nc-sa", "4.0", None, ("CC-BY-NC-SA-4.0", RightsBasis.CC_LICENSE, "4.0")),
        ("BY-SA", "3.0", "https://creativecommons.org/licenses/by-sa/3.0/de/", ("CC-BY-SA-3.0", RightsBasis.CC_LICENSE, "3.0")),
        ("cc0", "1.0", "https://creativecommons.org/publicdomain/zero/1.0/", ("CC0-1.0", RightsBasis.CC0, "1.0")),
        ("pdm", "1.0", "https://creativecommons.org/publicdomain/mark/1.0/", (licenses.PD_MARK, RightsBasis.PD_MARK, "1.0")),
        ("sampling+", "1.0", "https://creativecommons.org/licenses/sampling+/1.0/", None),
        ("nc-sampling+", "1.0", None, None),
        ("by", "9.9", None, None),
        ("by", None, None, None),
        ("mystery", "1.0", None, None),
        (None, None, None, None),
        # Contradicting or unrecognised URLs are not trusted.
        ("by", "2.0", "https://creativecommons.org/licenses/by-nc/2.0/", None),
        ("cc0", "1.0", "https://example.org/licence", None),
    ],
)
def test_map_license(code: str | None, version: str | None, url: str | None, expected: tuple[str, RightsBasis, str | None] | None) -> None:
    assert openverse.map_license(code, version, url) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("met", True),
        ("brooklynmuseum", True),
        ("smithsonian_air_and_space", True),
        ("finnish_heritage", True),
        ("flickr", False),
        ("", False),
        (None, False),
    ],
)
def test_is_institutional(source: str | None, expected: bool) -> None:
    assert openverse.is_institutional(source) is expected


# --- license goldens -------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"flickr_cc_by", "met_cc0", "inaturalist_by_nc", "sampling_plus"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = OpenverseProvider(HttpClient(create_client(settings())), settings())
    clip = provider._clip(openverse._Image.model_validate(case["input"]))
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))
