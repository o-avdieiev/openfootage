"""Shared provider contract suite.

Subclass ``ProviderContract`` in a ``Test*`` class and implement the hooks; every built-in provider does this, and
third-party providers can import this module to run the same checks. Hooks install respx routes with the provider's
own recorded fixtures, so the suite never touches the network.

Media types: the base hooks (``search_fixture``, ``details_fixture``, ...) describe the provider's *primary* lane,
video when it supports video and image otherwise. A provider that supports both also implements
``image_search_fixture`` and ``image_details_fixture`` (and ``route_image_search`` when image searches use another
endpoint); the image checks then run on those.
"""

import json
import logging
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any, ClassVar, Final

import httpx
import pytest
import respx
from pydantic import JsonValue

from openfootage.cache import TTLCache
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, create_client, host_allowed
from openfootage.licenses import apply_caveat_downgrade, flags_for
from openfootage.models import Caveat, Clip, Confidence, MediaType
from openfootage.providers.base import (
    IMAGE_CONTAINERS,
    PROTOCOL_VERSION,
    WEB_IMAGE_CONTAINERS,
    MetadataFilters,
    Provider,
    ProviderInfo,
    ProviderPage,
    ProviderSearch,
    supported_media_types,
    validate_clip_id,
)
from openfootage.redact import redact_url

TRAVERSAL_SAMPLES: Final = (".", "..", "../x", "a/b", "\\x", "%2e%2e", "a\x00b", "x" * 1024)
_DOWNGRADE: Final = frozenset({Caveat.THIRD_PARTY_CONTENT, Caveat.CONTRACTOR_MADE})


_URL_RE: Final = re.compile(r"((?:https?:)?//)([^/\s]+)(\S*)")
#: How a media URL can be malformed: an unclosed IPv6 bracket, a non-numeric port, an invalid IDNA label.
_BROKEN_URLS: Final = (r"\1[\2\3", r"\1\2:port\3", r"\1xn--0.\2\3")


def _break_urls(value: JsonValue, broken: str) -> JsonValue:
    if isinstance(value, dict):
        return {key: _break_urls(item, broken) for key, item in value.items()}
    if isinstance(value, list):
        return [_break_urls(item, broken) for item in value]
    if isinstance(value, str) and _URL_RE.fullmatch(value.strip()):
        return _URL_RE.sub(broken, value.strip(), count=1)
    return value


def _count_urls(value: JsonValue) -> int:
    if isinstance(value, dict):
        return sum(map(_count_urls, value.values()))
    if isinstance(value, list):
        return sum(map(_count_urls, value))
    return int(isinstance(value, str) and _URL_RE.fullmatch(value.strip()) is not None)


def _lists(value: JsonValue) -> list[list[JsonValue]]:
    children = value.values() if isinstance(value, dict) else value if isinstance(value, list) else ()
    own = [value] if isinstance(value, list) else []
    return own + [found for child in children for found in _lists(child)]


def _break_first_item(body: JsonValue, broken: str) -> JsonValue:
    """A copy of a search body whose first record (of the list holding the most URLs) has only malformed URLs."""
    copied: JsonValue = json.loads(json.dumps(body))
    records = max(_lists(copied), key=lambda items: sum(map(_count_urls, items)))
    records[0] = _break_urls(records[0], broken)
    return copied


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

    #: HTTP method of the provider's search requests (``"POST"`` for JSON-body search APIs).
    search_method: ClassVar[str] = "GET"

    def settings(self) -> Settings:
        """Settings the provider is built with. Keyed providers return one holding a test key (never a real one)."""
        return Settings()

    def rejected_key_response(self) -> httpx.Response:
        """How a keyed source answers a bad key: HTTP 401 by default; override for sources that use 403 or 400."""
        return httpx.Response(401, json={"error": "invalid API key"})

    def native_params(self, request: httpx.Request) -> dict[str, str]:
        """The native paging parameters of one search request: the URL query by default; JSON-body APIs parse the body."""
        return dict(request.url.params)

    def assert_key_sent(self, request: httpx.Request, key: str) -> None:
        """Check that one request carries the API key: in the URL (as a redacted parameter) or a header by default.

        Override for sources that exchange the key for a token first (OAuth client credentials): then the key is in
        the token request's form body and the other requests carry the token.
        """
        assert key in str(request.url) or key in request.headers.values()

    def extra_secrets(self) -> tuple[str, ...]:
        """Further secret values (a client id, a test bearer token) that must never leak, besides the API key."""
        return ()

    # --- media-type hooks (protocol 2) ---------------------------------------------------------------------------

    def media_types(self, info: ProviderInfo) -> frozenset[MediaType]:
        """Lanes to check; by default every media type the provider supports."""
        return supported_media_types(info)

    def image_search_fixture(self) -> JsonValue | None:
        """A recorded, non-empty image-lane search response. Required when the provider supports both video and image;
        an image-only provider leaves it ``None`` and ``search_fixture`` is used."""
        return None

    def route_image_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        """Route every image-lane search request to ``response``; the same route as video searches by default."""
        return self.route_search(respx_mock, response)

    def image_details_fixture(self, respx_mock: respx.MockRouter) -> str | None:
        """Install the routes a ``details`` call for an image needs and return the image's clip id. Required when the
        provider supports both video and image; an image-only provider leaves it ``None``."""
        return None

    # --- helpers -------------------------------------------------------------------------------------------------

    @pytest.fixture
    def cache(self) -> TTLCache[str, bytes]:
        return TTLCache(ttl_s=600, max_bytes=8 * 1024**2, size_of=len)

    @pytest.fixture
    def provider(self, cache: TTLCache[str, bytes]) -> Provider:
        settings = self.settings()
        http = HttpClient(create_client(settings), cache=cache, sleep=_no_sleep)
        return self.make_provider(http, settings)

    def api_key(self, provider: Provider) -> str | None:
        env_var = provider.info.requires_key
        return self.settings().api_key(env_var) if env_var else None

    def primary_media_type(self, info: ProviderInfo) -> MediaType:
        return MediaType.VIDEO if MediaType.VIDEO in self.media_types(info) else MediaType.IMAGE

    def request(self, info: ProviderInfo, offset: int = 0, size: int = 10, media_type: MediaType | None = None) -> ProviderSearch:
        return ProviderSearch(
            query="apollo",
            offset=offset,
            size=min(size, info.max_page_size),
            filters=MetadataFilters(),
            deadline=time.monotonic() + 60,
            media_type=media_type or self.primary_media_type(info),
        )

    async def search_with(self, provider: Provider, respx_mock: respx.MockRouter, body: JsonValue, offset: int = 0) -> ProviderPage:
        self.route_search(respx_mock, httpx.Response(200, json=body))
        return await provider.search(self.request(provider.info, offset))

    def _needs_images(self, info: ProviderInfo) -> None:
        if MediaType.IMAGE not in self.media_types(info):
            pytest.skip("source has no image lane")

    def _image_search_body(self, info: ProviderInfo) -> JsonValue:
        body = self.image_search_fixture()
        if body is None and self.primary_media_type(info) is MediaType.IMAGE:
            body = self.search_fixture()
        if body is None:
            pytest.fail("a provider with video and image lanes must implement image_search_fixture()")
        return body

    def _image_details_id(self, info: ProviderInfo, respx_mock: respx.MockRouter) -> str:
        clip_id = self.image_details_fixture(respx_mock)
        if clip_id is None and self.primary_media_type(info) is MediaType.IMAGE:
            clip_id = self.details_fixture(respx_mock)
        if clip_id is None:
            pytest.fail("a provider with video and image lanes must implement image_details_fixture()")
        return clip_id

    async def image_search_with(self, provider: Provider, respx_mock: respx.MockRouter, body: JsonValue) -> ProviderPage:
        self.route_image_search(respx_mock, httpx.Response(200, json=body))
        return await provider.search(self.request(provider.info, media_type=MediaType.IMAGE))

    @staticmethod
    def check_license(clip: Clip) -> None:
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

    # --- contract ------------------------------------------------------------------------------------------------

    @pytest.mark.parametrize("media_type", MediaType)
    @pytest.mark.parametrize("broken", _BROKEN_URLS)
    async def test_malformed_urls_affect_only_their_item(
        self, provider: Provider, respx_mock: respx.MockRouter, media_type: MediaType, broken: str
    ) -> None:
        if media_type not in self.media_types(provider.info):
            pytest.skip(f"source has no {media_type.value} lane")
        search: Callable[[Provider, respx.MockRouter, JsonValue], Awaitable[ProviderPage]]
        if media_type is self.primary_media_type(provider.info):
            body, search = self.search_fixture(), self.search_with
        else:
            body, search = self._image_search_body(provider.info), self.image_search_with
        expected = await search(provider, respx_mock, body)
        fresh = self.make_provider(HttpClient(create_client(self.settings()), sleep=_no_sleep), self.settings())
        page = await search(fresh, respx_mock, _break_first_item(body, broken))
        assert len(page.clips) == len(expected.clips)
        # Sources may order records themselves, so the broken one is not always first.
        assert sum(clip != other for clip, other in zip(page.clips, expected.clips, strict=True)) <= 1
        page = await search(fresh, respx_mock, _break_urls(body, broken))
        assert len(page.clips) == len(expected.clips)

    @pytest.mark.parametrize("media_type", MediaType)
    @pytest.mark.parametrize("broken", _BROKEN_URLS)
    async def test_malformed_urls_in_details_are_never_offered(
        self, provider: Provider, respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch, media_type: MediaType, broken: str
    ) -> None:
        if media_type not in self.media_types(provider.info):
            pytest.skip(f"source has no {media_type.value} lane")
        primary = media_type is self.primary_media_type(provider.info)
        clip_id = self.details_fixture(respx_mock) if primary else self._image_details_id(provider.info, respx_mock)
        original = HttpClient._request

        async def request(http: HttpClient, *args: Any, **kwargs: Any) -> JsonValue:  # noqa: ANN401 - forwards every argument
            return _break_urls(await original(http, *args, **kwargs), broken)

        monkeypatch.setattr(HttpClient, "_request", request)
        try:
            details = await provider.details(clip_id)
        except OpenFootageError:
            return  # a clean error is fine; any other exception is not
        for rendition in details.renditions:
            assert host_allowed(httpx.URL(rendition.url), provider.info.download_host_suffixes)

    def test_info_is_valid_and_protocol_v1(self, provider: Provider) -> None:
        info = provider.info
        assert isinstance(info, ProviderInfo)
        assert info.protocol_version == PROTOCOL_VERSION
        assert ProviderInfo.model_validate_json(info.model_dump_json()) == info
        assert info.homepage.startswith("https://")
        assert info.terms_url.startswith("https://")
        assert info.download_host_suffixes
        assert info.media_types
        assert self.media_types(info) <= supported_media_types(info)

    async def test_search_fixture_maps_clips(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        assert page.clips
        assert len(page.clips) == page.native_count
        primary = self.primary_media_type(provider.info)
        for clip in page.clips:
            assert clip.source == provider.info.id
            assert clip.title
            assert clip.page_url.startswith("https://")
            assert clip.thumbnail_url is None or clip.thumbnail_url.startswith("https://")
            if clip.unusable_reason is None:
                assert clip.media_type is primary
                if primary is MediaType.IMAGE:
                    assert clip.duration_s is None

    async def test_licenses_internally_consistent(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        for clip in page.clips:
            self.check_license(clip)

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
        assert route.calls
        assert all(call.request.method == self.search_method for call in route.calls)
        sent = [self.native_params(call.request) for call in route.calls]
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
        assert details.clip.media_type is self.primary_media_type(provider.info)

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

    # --- API keys (sources with ``requires_key``) ----------------------------------------------------------------

    async def test_api_key_is_sent_but_never_leaks(
        self, provider: Provider, cache: TTLCache[str, bytes], respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
    ) -> None:
        key = self.api_key(provider)
        if provider.info.requires_key is None:
            pytest.skip("source needs no API key")
        assert key, "settings() must return Settings holding a test key for a keyed source"
        caplog.set_level(logging.DEBUG)
        await self.search_with(provider, respx_mock, self.search_fixture())
        clip_id = self.details_fixture(respx_mock)
        await provider.details(clip_id)
        await provider.resolve_download(clip_id, "best")
        assert respx_mock.calls
        for call in respx_mock.calls:
            request = call.request
            # The key travels in a header or a query parameter, and a query key is always a redacted parameter.
            self.assert_key_sent(request, key)
        for secret in (key, *self.extra_secrets()):
            for call in respx_mock.calls:
                assert secret not in redact_url(str(call.request.url))
            for cache_key in cache.stored_keys():
                assert secret not in cache_key
            assert secret not in caplog.text
            assert secret not in repr(provider)
            assert secret not in provider.info.model_dump_json()

    async def test_api_key_absent_from_errors(
        self, provider: Provider, respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture
    ) -> None:
        key = self.api_key(provider)
        if provider.info.requires_key is None or not key:
            pytest.skip("source needs no API key")
        caplog.set_level(logging.DEBUG)
        for status in (401, 403, 404, 500, 503):
            respx_mock.reset()
            self.route_search(respx_mock, httpx.Response(status, json={"error": "nope"}))
            with pytest.raises(OpenFootageError) as exc:
                await provider.search(self.request(provider.info))
            assert key not in str(exc.value)
            assert key not in exc.value.model_message()
            assert key not in repr(exc.value.context)
        assert key not in caplog.text

    async def test_rejected_api_key_maps_to_api_key_rejected(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        if provider.info.requires_key is None:
            pytest.skip("source needs no API key")
        self.route_search(respx_mock, self.rejected_key_response())
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(self.request(provider.info))
        assert exc.value.code is ErrorCode.API_KEY_REJECTED
        assert exc.value.context.get("env_var") == provider.info.requires_key
        assert not exc.value.retryable

    async def test_missing_api_key_raises_missing_api_key(
        self, monkeypatch: pytest.MonkeyPatch, provider: Provider, respx_mock: respx.MockRouter
    ) -> None:
        env_var = provider.info.requires_key
        if env_var is None:
            pytest.skip("source needs no API key")
        monkeypatch.delenv(env_var, raising=False)
        field = env_var.removeprefix("OPENFOOTAGE_").lower()
        settings = self.settings()
        if env_var.startswith("OPENFOOTAGE_") and field in Settings.model_fields:
            settings = settings.model_copy(update={field: None})
        keyless = self.make_provider(HttpClient(create_client(settings), sleep=_no_sleep), settings)
        clip_id = self.details_fixture(respx_mock)
        with pytest.raises(OpenFootageError) as search_exc:
            await keyless.search(self.request(keyless.info))
        with pytest.raises(OpenFootageError) as details_exc:
            await keyless.details(clip_id)
        for exc in (search_exc, details_exc):
            assert exc.value.code is ErrorCode.MISSING_API_KEY
            assert exc.value.context.get("env_var") == env_var
        assert not respx_mock.calls

    # --- image lane (providers whose media types include image) -------------------------------------------------

    async def test_image_search_maps_image_clips(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self._needs_images(provider.info)
        page = await self.image_search_with(provider, respx_mock, self._image_search_body(provider.info))
        assert page.clips
        assert len(page.clips) == page.native_count
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        for clip in page.clips:
            assert clip.source == provider.info.id
            assert clip.page_url.startswith("https://")
            assert clip.thumbnail_url is None or clip.thumbnail_url.startswith("https://")
            assert validate_clip_id(provider.info, clip.clip_id) == clip.clip_id
        for clip in usable:
            assert clip.media_type is MediaType.IMAGE
            assert clip.duration_s is None
            assert clip.title
            self.check_license(clip)

    async def test_image_search_sends_one_lane_per_request(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self._needs_images(provider.info)
        route = self.route_image_search(respx_mock, httpx.Response(200, json=self._image_search_body(provider.info)))
        await provider.search(self.request(provider.info, media_type=MediaType.IMAGE))
        assert 1 <= route.call_count <= 2  # at most two native requests per window

    async def test_image_details_return_an_image_with_image_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self._needs_images(provider.info)
        clip_id = self._image_details_id(provider.info, respx_mock)
        details = await provider.details(clip_id)
        assert details.clip.media_type is MediaType.IMAGE
        assert details.clip.duration_s is None
        ids = [r.id for r in details.renditions]
        assert ids
        assert len(ids) == len(set(ids))
        for rendition in details.renditions:
            assert rendition.container.lower() in IMAGE_CONTAINERS, rendition.container
            assert host_allowed(httpx.URL(rendition.url), provider.info.download_host_suffixes), rendition.url
        for wanted in ("best", "smallest", *ids):
            target = await provider.resolve_download(clip_id, wanted)
            assert target.rendition.id in ids
            assert host_allowed(httpx.URL(target.url), provider.info.download_host_suffixes), target.url
        if any(r.container.lower() in WEB_IMAGE_CONTAINERS for r in details.renditions):
            for wanted in ("best", "smallest"):
                target = await provider.resolve_download(clip_id, wanted)
                assert target.rendition.container.lower() in WEB_IMAGE_CONTAINERS

    async def test_clip_ids_unique_across_lanes(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        """``details(clip_id)`` infers the media type from the id, so no id may name a video and an image."""
        self._needs_images(provider.info)
        if MediaType.VIDEO not in self.media_types(provider.info):
            pytest.skip("source has one lane")
        videos = await self.search_with(provider, respx_mock, self.search_fixture())
        respx_mock.reset()
        images = await self.image_search_with(provider, respx_mock, self._image_search_body(provider.info))
        video_ids = {c.clip_id for c in videos.clips if c.unusable_reason is None}
        image_ids = {c.clip_id for c in images.clips if c.unusable_reason is None}
        assert not video_ids & image_ids
