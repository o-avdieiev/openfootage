"""Shared provider contract suite.

Subclass ``ProviderContract`` in a ``Test*`` class and implement the hooks; every built-in provider does this, and
third-party providers can import this module to run the same checks. Hooks install respx routes with the provider's
own recorded fixtures, so the suite never touches the network.
"""

import time
from abc import ABC, abstractmethod
from typing import ClassVar, Final

import httpx
import pytest
import respx
from pydantic import JsonValue

from openfootage.cache import TTLCache
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, create_client, host_allowed
from openfootage.licenses import apply_caveat_downgrade, flags_for
from openfootage.models import Caveat, Confidence
from openfootage.providers.base import (
    PROTOCOL_VERSION,
    MetadataFilters,
    Provider,
    ProviderInfo,
    ProviderPage,
    ProviderSearch,
    validate_clip_id,
)

TRAVERSAL_SAMPLES: Final = (".", "..", "../x", "a/b", "\\x", "%2e%2e", "a\x00b", "x" * 1024)
_DOWNGRADE: Final = frozenset({Caveat.THIRD_PARTY_CONTENT, Caveat.CONTRACTOR_MADE})


async def _no_sleep(_seconds: float) -> None:
    return None


class ProviderContract(ABC):
    pytestmark: ClassVar[list[pytest.MarkDecorator]] = [pytest.mark.respx(assert_all_called=False, assert_all_mocked=True)]

    # --- hooks ---------------------------------------------------------------------------------------------------

    @abstractmethod
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider: ...

    @abstractmethod
    def search_fixture(self) -> JsonValue:
        """A recorded, non-empty search response body."""

    @abstractmethod
    def empty_fixture(self) -> JsonValue:
        """A search response body with no results."""

    @abstractmethod
    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        """A search response containing one unusable record, and the number of native records in it."""

    @abstractmethod
    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        """Install the routes a ``details`` call needs and return the clip id to ask for."""

    @abstractmethod
    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        """Route every search request of the provider to ``response``."""

    @abstractmethod
    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        """Query parameters (a subset per request) the provider must send for the window ``offset``/``size``."""

    def error_200_fixture(self) -> JsonValue | None:
        """An error body the source serves with HTTP 200, or ``None`` if it has none."""
        return None

    def deep_paging_response(self) -> httpx.Response | None:
        """The response the source gives past its deep-paging cap, or ``None`` if it has no cap."""
        return None

    # --- helpers -------------------------------------------------------------------------------------------------

    @pytest.fixture
    def provider(self) -> Provider:
        cache: TTLCache[str, bytes] = TTLCache(ttl_s=600, max_bytes=8 * 1024**2, size_of=len)
        http = HttpClient(create_client(Settings()), cache=cache, sleep=_no_sleep)
        return self.make_provider(http, Settings())

    def request(self, info: ProviderInfo, offset: int = 0, size: int = 10) -> ProviderSearch:
        return ProviderSearch(
            query="apollo", offset=offset, size=min(size, info.max_page_size), filters=MetadataFilters(), deadline=time.monotonic() + 60
        )

    async def search_with(self, provider: Provider, respx_mock: respx.MockRouter, body: JsonValue, offset: int = 0) -> ProviderPage:
        self.route_search(respx_mock, httpx.Response(200, json=body))
        return await provider.search(self.request(provider.info, offset))

    # --- contract ------------------------------------------------------------------------------------------------

    def test_info_is_valid_and_protocol_v1(self, provider: Provider) -> None:
        info = provider.info
        assert isinstance(info, ProviderInfo)
        assert info.protocol_version == PROTOCOL_VERSION
        assert ProviderInfo.model_validate_json(info.model_dump_json()) == info
        assert info.homepage.startswith("https://")
        assert info.terms_url.startswith("https://")
        assert info.download_host_suffixes

    async def test_search_fixture_maps_clips(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        assert page.clips
        assert len(page.clips) == page.native_count
        for clip in page.clips:
            assert clip.source == provider.info.id
            assert clip.title
            assert clip.page_url.startswith("https://")
            assert clip.thumbnail_url is None or clip.thumbnail_url.startswith("https://")

    async def test_licenses_internally_consistent(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        for clip in page.clips:
            lic = clip.license
            assert lic.attribution_text.strip()
            assert apply_caveat_downgrade(lic) == lic
            commercial, derivatives, attribution, share_alike = flags_for(lic.id, lic.basis)
            assert lic.derivatives_allowed in (derivatives, None)
            assert lic.share_alike in (share_alike, None)
            # Providers may only make attribution stricter than the license id implies.
            assert lic.attribution_required in (attribution, True, None)
            if lic.caveats & _DOWNGRADE:
                assert lic.commercial_use is None
                assert Confidence.INFERRED.at_least(lic.confidence)
            else:
                assert lic.commercial_use in (commercial, None)

    async def test_http_200_error_body_raises(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = self.error_200_fixture()
        if body is None:
            pytest.skip("source has no HTTP-200 error format")
        self.route_search(respx_mock, httpx.Response(200, json=body))
        with pytest.raises(OpenFootageError):
            await provider.search(self.request(provider.info))

    async def test_http_200_error_body_not_cached(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = self.error_200_fixture()
        if body is None:
            pytest.skip("source has no HTTP-200 error format")
        route = self.route_search(respx_mock, httpx.Response(200, json=body))
        with pytest.raises(OpenFootageError):
            await provider.search(self.request(provider.info))
        failed_calls = route.call_count
        route.side_effect = None
        route.return_value = httpx.Response(200, json=self.search_fixture())
        page = await provider.search(self.request(provider.info))
        assert page.clips
        assert route.call_count > failed_calls
        calls_after_success = route.call_count
        await provider.search(self.request(provider.info))
        assert route.call_count == calls_after_success

    async def test_http_5xx_raises(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(500))
        with pytest.raises(OpenFootageError):
            await provider.search(self.request(provider.info))

    async def test_malformed_json_raises(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(200, text="<html>Service unavailable</html>"))
        with pytest.raises(OpenFootageError):
            await provider.search(self.request(provider.info))

    async def test_empty_results_is_exhausted_empty_page(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.empty_fixture())
        assert page.clips == ()
        assert page.native_count == 0
        assert page.exhausted

    async def test_non_exhausted_page_makes_progress(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        for body in (self.search_fixture(), self.unusable_item_fixture()[0]):
            respx_mock.reset()
            page = await self.search_with(provider, respx_mock, body)
            assert page.exhausted or page.native_count > 0

    async def test_unusable_record_becomes_unusable_clip(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        """Providers never drop a record: one clip per native record keeps cursor positions exact."""
        body, native_records = self.unusable_item_fixture()
        page = await self.search_with(provider, respx_mock, body)
        assert page.native_count == native_records
        assert len(page.clips) == native_records
        assert any(clip.unusable_reason for clip in page.clips)

    async def test_one_clip_per_native_record(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        assert len(page.clips) == page.native_count

    async def test_mid_page_offset_maps_to_native_params(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        size = min(10, provider.info.max_page_size)
        offset = size + 3
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        await provider.search(self.request(provider.info, offset, size))
        sent = [dict(call.request.url.params) for call in route.calls]
        for expected in self.expected_native_params(offset, size):
            assert any(expected.items() <= params.items() for params in sent), (expected, sent)

    async def test_deep_paging_cap_reports_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        response = self.deep_paging_response()
        if response is None:
            pytest.skip("source has no deep-paging cap")
        self.route_search(respx_mock, response)
        offset = provider.info.max_offset or 10_000
        page = await provider.search(self.request(provider.info, offset))
        assert page.exhausted
        assert any(w.code is ErrorCode.DEEP_PAGING_LIMIT for w in page.warnings)

    async def test_clip_id_pattern_accepts_fixture_ids(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        for clip in page.clips:
            assert validate_clip_id(provider.info, clip.clip_id) == clip.clip_id

    @pytest.mark.parametrize("sample", TRAVERSAL_SAMPLES)
    async def test_clip_id_pattern_rejects_traversal(self, provider: Provider, sample: str) -> None:
        with pytest.raises(OpenFootageError) as exc:
            validate_clip_id(provider.info, sample)
        assert exc.value.code is ErrorCode.INVALID_ARGUMENT
        with pytest.raises(OpenFootageError):
            await provider.details(sample)
        with pytest.raises(OpenFootageError):
            await provider.resolve_download(sample, "best")

    async def test_resolve_download_urls_are_https_and_allowlisted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clip_id = self.details_fixture(respx_mock)
        details = await provider.details(clip_id)
        for wanted in ("best", "smallest", *(r.id for r in details.renditions)):
            target = await provider.resolve_download(clip_id, wanted)
            assert host_allowed(httpx.URL(target.url), provider.info.download_host_suffixes), target.url

    async def test_resolve_download_returns_concrete_rendition_id(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clip_id = self.details_fixture(respx_mock)
        ids = {r.id for r in (await provider.details(clip_id)).renditions}
        for wanted in ("best", "smallest"):
            target = await provider.resolve_download(clip_id, wanted)
            assert target.rendition.id in ids
            assert target.rendition.id not in ("best", "smallest")

    async def test_details_renditions_have_unique_ids(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        details = await provider.details(self.details_fixture(respx_mock))
        ids = [r.id for r in details.renditions]
        assert ids
        assert len(ids) == len(set(ids))
        assert details.clip.source == provider.info.id

    async def test_requests_carry_user_agent(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        await self.search_with(provider, respx_mock, self.search_fixture())
        await provider.details(self.details_fixture(respx_mock))
        assert respx_mock.calls
        for call in respx_mock.calls:
            assert call.request.headers["User-Agent"].startswith("openfootage/")

    async def test_no_unmocked_requests(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        # respx raises on any request without a route (assert_all_mocked), so a provider that calls
        # anything beyond its declared endpoints fails here.
        await self.search_with(provider, respx_mock, self.search_fixture())
        clip_id = self.details_fixture(respx_mock)
        await provider.details(clip_id)
        await provider.resolve_download(clip_id, "best")
