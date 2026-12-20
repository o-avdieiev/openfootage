import json

import httpx
import pytest
import respx
from pydantic import JsonValue, ValidationError

from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient
from openfootage.models import Clip
from openfootage.providers.base import Provider, ProviderPage
from tests.providers.contract import ProviderContract
from tests.providers.fake_provider import API, FakeProvider, KeyedHeaderPostFakeProvider, KeyedQueryFakeProvider

ITEMS: list[JsonValue] = [
    {"id": "clip-1", "title": "Saturn V launch", "license": "cc-zero", "duration": 30.0, "height": 1080},
    {"id": "clip-2", "title": "Lunar module", "license": "cc-by-sa-4.0", "credit": "Jane Doe"},
    {"id": "clip-3", "title": "Mission control", "license": "pd-usgov", "third_party": True},
    {"id": "clip-4", "title": "Splashdown", "license": "cc-by-nc-4.0"},
    {"id": "clip-5", "title": "Unknown rights", "license": "all-rights-reserved"},
]


class TestFakeProviderContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return FakeProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        return {"results": ITEMS, "has_more": True, "total": 40}

    def empty_fixture(self) -> JsonValue:
        return {"results": [], "has_more": False, "total": 0}

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        return {"results": [*ITEMS[:2], {"title": "record without an id"}], "has_more": True}, 3

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        files = [
            {"name": "1080.mp4", "url": "https://media.fake-footage.example/clip-1/1080.mp4", "height": 1080, "bytes": 9000},
            {"name": "360.webm", "url": "https://cdn.media.fake-footage.example/clip-1/360.webm", "height": 360, "bytes": 900},
        ]
        respx_mock.get(f"{API}/items/clip-1").respond(200, json={**ITEMS[0], "files": files})  # type: ignore[dict-item]
        return "clip-1"

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(f"{API}/search").mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        return [{"offset": str(offset), "limit": str(size), "q": "apollo"}]

    def error_200_fixture(self) -> JsonValue:
        return {"error": {"code": "busy", "info": "try later"}}

    def deep_paging_response(self) -> httpx.Response:
        return httpx.Response(400, json={"error": "offset too deep"})

    # provider-specific checks

    async def test_unusable_kind_becomes_hidden_clip(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, {"results": [{"id": "img-1", "title": "A photo", "kind": "image"}]})
        assert page.clips[0].unusable_reason == "not a video (image)"
        assert page.exhausted is False

    async def test_unexpected_shape_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        with pytest.raises(OpenFootageError) as exc:
            await self.search_with(provider, respx_mock, {"rows": []})
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_other_400_is_raised(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(400, json={"error": "bad query"}))
        with pytest.raises(OpenFootageError):
            await provider.search(self.request(provider.info))

    async def test_details_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(f"{API}/items/missing").respond(404)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("missing")
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_server_error_and_bad_shape(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(f"{API}/items/broken").respond(500)
        respx_mock.get(f"{API}/items/odd").respond(200, json={"nothing": True})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("broken")
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("odd")
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_unknown_rendition(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clip_id = self.details_fixture(respx_mock)
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download(clip_id, "8k.mov")
        assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND


TEST_KEY = "fake-test-key-0123456789"


class TestKeyedQueryFakeProviderContract(TestFakeProviderContract):
    """A query-parameter key: the whole contract suite plus the API-key checks."""

    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return KeyedQueryFakeProvider(http, settings)

    def settings(self) -> Settings:
        return Settings(pexels_api_key=TEST_KEY)  # type: ignore[arg-type]  # pydantic coerces str to SecretStr

    async def test_forbidden_is_also_rejected(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(403))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(self.request(provider.info))
        assert exc.value.code is ErrorCode.API_KEY_REJECTED


class TestKeyedHeaderPostFakeProviderContract(TestKeyedQueryFakeProviderContract):
    """A header key and a POST search: exercises ``search_method`` and ``native_params``."""

    search_method = "POST"

    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return KeyedHeaderPostFakeProvider(http, settings)

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.post(f"{API}/search").mock(return_value=response)

    def native_params(self, request: httpx.Request) -> dict[str, str]:
        return {name: str(value) for name, value in json.loads(request.content).items()}


def test_provider_page_rejects_more_clips_than_native(provider_clip: Clip) -> None:
    with pytest.raises(ValidationError):
        ProviderPage(clips=(provider_clip, provider_clip), native_count=1, exhausted=False)


@pytest.fixture
def provider_clip() -> Clip:
    from tests.providers.fake_provider import scripted_license

    return Clip(source="fake", clip_id="a", title="A", page_url="https://x.example/a", license=scripted_license(True))
