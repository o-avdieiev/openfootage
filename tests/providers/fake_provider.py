"""Fake providers for tests.

``FakeProvider`` talks to a small invented JSON API over HTTP (mocked with respx) and passes the contract suite;
it doubles as a worked example of a provider. ``ScriptedProvider`` serves scripted pages, delays and failures
without HTTP, for service tests.
"""

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import ClassVar, Final
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, HttpStatusError, url_allowed
from openfootage.licenses import AttributionParts
from openfootage.models import Caveat, Clip, ClipDetails, Confidence, License, MediaType, Rendition, RightsBasis
from openfootage.providers.base import (
    PROTOCOL_VERSION,
    DownloadTarget,
    Paging,
    ProviderFactory,
    ProviderInfo,
    ProviderPage,
    ProviderSearch,
    pick_rendition,
    unusable_clip,
    validate_clip_id,
)

API: Final = "https://api.fake-footage.example"
MEDIA_HOST: Final = "media.fake-footage.example"


class _FakeItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    title: str
    kind: str = "video"
    license: str = "unknown"
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    credit: str | None = None
    third_party: bool = False
    ai_generated: bool = False


class _FakeFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    url: str
    width: int | None = None
    height: int | None = None
    bytes: int | None = None


class _FakeDetails(_FakeItem):
    files: list[_FakeFile] = []


def _has_no_error(body: JsonValue) -> bool:
    return not (isinstance(body, dict) and "error" in body)


class FakeProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="fake",
        name="Fake Footage",
        homepage="https://fake-footage.example",
        terms_url="https://fake-footage.example/terms",
        license_summary="Invented test data",
        protocol_version=PROTOCOL_VERSION,
        paging=Paging.OFFSET,
        max_page_size=50,
        max_offset=1000,
        download_host_suffixes=(MEDIA_HOST,),
        clip_id_pattern=r"[a-z0-9][a-z0-9-]{0,63}",
        media_types=frozenset({MediaType.VIDEO, MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    async def _fetch(self, url: str, *, params: dict[str, str | int] | None = None, deadline: float | None = None) -> JsonValue:
        return await self._http.get_json(
            self.info.id, self._politeness, url, params=params, deadline=deadline, accept=_has_no_error, error_body=True
        )

    async def _fetch_search(self, params: dict[str, str | int], deadline: float) -> JsonValue:
        return await self._fetch(f"{API}/search", params=params, deadline=deadline)

    def _license(self, item: _FakeItem) -> License:
        parts = AttributionParts(title=item.title, author=item.credit, source_name=self.info.name, page_url=self._page_url(item.id))
        mapped = licenses.from_commons_code(item.license)
        if mapped is None:
            return licenses.unknown_license(parts)
        license_id, basis, version = mapped
        caveats = [Caveat.THIRD_PARTY_CONTENT] if item.third_party else []
        if item.ai_generated:
            caveats.append(Caveat.AI_GENERATED)
        return licenses.build_license(
            license_id=license_id, basis=basis, confidence=Confidence.EXPLICIT_PER_ITEM, parts=parts, version=version, caveats=caveats
        )

    def _page_url(self, clip_id: str) -> str:
        return f"https://fake-footage.example/clips/{quote(clip_id)}"

    def _clip(self, item: _FakeItem, lane: MediaType | None = None) -> Clip:
        """``lane`` is the media type searched; ``None`` (details) takes the type from the record itself."""
        kinds = {media_type.value: media_type for media_type in MediaType}
        media_type = kinds.get(item.kind, lane or MediaType.VIDEO)
        wanted = lane or media_type
        unusable = None if item.kind == wanted.value else f"not a {wanted.value} ({item.kind})"
        return Clip(
            source=self.info.id,
            clip_id=item.id,
            media_type=media_type,
            unusable_reason=unusable,
            title=item.title,
            duration_s=item.duration if media_type is MediaType.VIDEO else None,
            width=item.width,
            height=item.height,
            page_url=self._page_url(item.id),
            creator=item.credit,
            license=self._license(item),
        )

    async def search(self, request: ProviderSearch) -> ProviderPage:
        params: dict[str, str | int] = {"q": request.query, "offset": request.offset, "limit": request.size}
        if request.media_type is not MediaType.VIDEO:
            params["type"] = request.media_type.value
        try:
            body = await self._fetch_search(params, request.deadline)
        except HttpStatusError as exc:
            if exc.status == 400 and isinstance(exc.body, dict) and "too deep" in str(exc.body.get("error")):
                warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
                return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))
            raise
        if not isinstance(body, dict) or not isinstance(body.get("results"), list):
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        raw_items = body["results"]
        assert isinstance(raw_items, list)
        clips: list[Clip] = []
        for position, raw in enumerate(raw_items):
            try:
                clips.append(self._clip(_FakeItem.model_validate(raw), request.media_type))
            except ValidationError:
                clips.append(unusable_clip(self.info, position, "unparseable record"))  # never dropped
        total = body.get("total")
        return ProviderPage(
            clips=tuple(clips),
            native_count=len(raw_items),
            exhausted=body.get("has_more") is False,
            total=total if isinstance(total, int) else None,
        )

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        try:
            body = await self._fetch(f"{API}/items/{quote(clip_id, safe='')}")
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            raise
        try:
            item = _FakeDetails.model_validate(body)
        except ValidationError:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected details shape") from None
        renditions = tuple(
            Rendition(id=f.name, url=f.url, container=f.name.rsplit(".", 1)[-1], width=f.width, height=f.height, bytes=f.bytes)
            for f in item.files
            if url_allowed(f.url, self.info.download_host_suffixes)
        )
        return ClipDetails(clip=self._clip(item), renditions=renditions)

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=details.clip.media_type)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


class ImageOnlyFakeProvider(FakeProvider):
    """FakeProvider with only an image lane (the Openverse/museum shape)."""

    info: ClassVar[ProviderInfo] = FakeProvider.info.model_copy(update={"id": "fake_images", "media_types": frozenset({MediaType.IMAGE})})


# --- keyed variants (exercise the API-key parts of the contract suite) ----------------------------------------------

FAKE_KEY_ENV: Final = "OPENFOOTAGE_PEXELS_API_KEY"  # reuses a real key setting so the Settings path is exercised


class KeyedQueryFakeProvider(FakeProvider):
    """FakeProvider that needs a key, sent as the ``api_key`` query parameter; a refused key is HTTP 401/403."""

    info: ClassVar[ProviderInfo] = FakeProvider.info.model_copy(update={"id": "fake_keyed_query", "requires_key": FAKE_KEY_ENV})

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        super().__init__(http, settings)
        self._key = settings.api_key(FAKE_KEY_ENV)

    def _require_key(self) -> str:
        if self._key is None:
            raise ProviderError(ErrorCode.MISSING_API_KEY, source=self.info.id, env_var=FAKE_KEY_ENV)
        return self._key

    def _rejected(self, exc: HttpStatusError) -> ProviderError:
        if exc.status in (401, 403):
            return ProviderError(ErrorCode.API_KEY_REJECTED, source=self.info.id, env_var=FAKE_KEY_ENV)
        return exc

    async def _fetch(self, url: str, *, params: dict[str, str | int] | None = None, deadline: float | None = None) -> JsonValue:
        keyed: dict[str, str | int] = {**(params or {}), "api_key": self._require_key()}
        try:
            return await super()._fetch(url, params=keyed, deadline=deadline)
        except HttpStatusError as exc:
            raise self._rejected(exc) from None


class KeyedHeaderPostFakeProvider(KeyedQueryFakeProvider):
    """Key in an ``x-api-key`` header and a POST search with a JSON body (the NARA/NOAA shapes)."""

    info: ClassVar[ProviderInfo] = FakeProvider.info.model_copy(update={"id": "fake_keyed_post", "requires_key": FAKE_KEY_ENV})

    async def _fetch(self, url: str, *, params: dict[str, str | int] | None = None, deadline: float | None = None) -> JsonValue:
        headers = {"x-api-key": self._require_key()}
        try:
            return await self._http.get_json(
                self.info.id, self._politeness, url, params=params, deadline=deadline, accept=_has_no_error, headers=headers
            )
        except HttpStatusError as exc:
            raise self._rejected(exc) from None

    async def _fetch_search(self, params: dict[str, str | int], deadline: float) -> JsonValue:
        headers = {"x-api-key": self._require_key()}
        body: JsonValue = dict(params)
        try:
            return await self._http.post_json(
                self.info.id,
                self._politeness,
                f"{API}/search",
                json_body=body,
                deadline=deadline,
                accept=_has_no_error,
                error_body=True,
                headers=headers,
            )
        except HttpStatusError as exc:
            if exc.status in (401, 403):
                raise self._rejected(exc) from None
            raise


# --- scripted provider for service tests -------------------------------------------------------------------------


def scripted_license(
    commercial: bool | None,
    *,
    confidence: Confidence = Confidence.EXPLICIT_PER_ITEM,
    title: str = "t",
    page_url: str = "https://x.example/",
) -> License:
    parts = AttributionParts(title=title, author=None, source_name="Scripted", page_url=page_url)
    if commercial is None:
        return licenses.unknown_license(parts)
    license_id = "CC-BY-4.0" if commercial else "CC-BY-NC-4.0"
    return licenses.build_license(license_id=license_id, basis=RightsBasis.CC_LICENSE, confidence=confidence, parts=parts)


@dataclass
class ScriptedItem:
    clip_id: str
    title: str | None = None
    commercial: bool | None = True
    duration_s: float | None = None
    height: int | None = None
    unusable: bool = False
    dropped: bool = False  # counted in native_count but not returned as a clip
    confidence: Confidence = Confidence.EXPLICIT_PER_ITEM
    media_type: MediaType = MediaType.VIDEO  # the lane the item is served in
    width: int | None = None
    ai_generated: bool = False


@dataclass
class Script:
    """Native result list plus behaviour knobs for a ScriptedProvider."""

    items: Sequence[ScriptedItem] = ()
    delay_s: float = 0.0
    fail_with: Callable[[ProviderSearch], Exception | None] | None = None
    empty_progress_at: int | None = None  # offset at which a non-exhausted empty page is returned
    renditions: Sequence[Rendition] = ()
    calls: list[ProviderSearch] = field(default_factory=list)


def make_scripted_provider(
    source_id: str,
    script: Script,
    *,
    default_enabled: bool = True,
    max_page_size: int = 50,
    max_offset: int | None = 10_000,
    media_types: frozenset[MediaType] = frozenset({MediaType.VIDEO}),
    protocol_version: int = PROTOCOL_VERSION,
) -> ProviderFactory:
    """Build a provider class with its own ProviderInfo, usable as a ``ProviderFactory``.

    Each lane serves the script's items of that media type, in order.
    """

    class ScriptedProvider:
        info: ClassVar[ProviderInfo] = ProviderInfo(
            id=source_id,
            name=f"Scripted {source_id}",
            homepage="https://scripted.example",
            terms_url="https://scripted.example/terms",
            license_summary="Scripted test data",
            protocol_version=protocol_version,
            default_enabled=default_enabled,
            paging=Paging.OFFSET,
            max_page_size=max_page_size,
            max_offset=max_offset,
            download_host_suffixes=("media.scripted.example",),
            clip_id_pattern=r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}",
            media_types=media_types,
        )

        def __init__(self, http: HttpClient, settings: Settings) -> None:
            self.script = script

        def _clip(self, item: ScriptedItem) -> Clip:
            title = item.title or f"{source_id} clip {item.clip_id}"
            page_url = f"https://scripted.example/{source_id}/{item.clip_id}"
            lic = scripted_license(item.commercial, confidence=item.confidence, title=title, page_url=page_url)
            if item.ai_generated:
                lic = lic.model_copy(update={"caveats": lic.caveats | {Caveat.AI_GENERATED}})
            return Clip(
                source=source_id,
                clip_id=item.clip_id,
                media_type=item.media_type,
                unusable_reason="unusable" if item.unusable else None,
                title=title,
                duration_s=item.duration_s,
                width=item.width,
                height=item.height,
                page_url=page_url,
                license=lic,
            )

        async def search(self, request: ProviderSearch) -> ProviderPage:
            script.calls.append(request)
            if script.delay_s:
                await asyncio.sleep(script.delay_s)
            if script.fail_with is not None:
                error = script.fail_with(request)
                if error is not None:
                    raise error
            if script.empty_progress_at is not None and request.offset >= script.empty_progress_at:
                return ProviderPage(clips=(), native_count=0, exhausted=False)
            lane = [item for item in script.items if item.media_type is request.media_type]
            window = lane[request.offset : request.offset + request.size]
            clips = tuple(self._clip(item) for item in window if not item.dropped)
            exhausted = request.offset + request.size >= len(lane)
            return ProviderPage(clips=clips, native_count=len(window), exhausted=exhausted, total=len(lane))

        async def details(self, clip_id: str) -> ClipDetails:
            clip_id = validate_clip_id(self.info, clip_id)
            for item in script.items:
                if item.clip_id == clip_id:
                    return ClipDetails(clip=self._clip(item), renditions=tuple(script.renditions))
            raise OpenFootageError(ErrorCode.CLIP_NOT_FOUND, source=source_id, clip_id=clip_id)

        async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
            details = await self.details(clip_id)
            chosen = pick_rendition(details.renditions, rendition, source=source_id, media_type=details.clip.media_type)
            return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)

    ScriptedProvider.__name__ = f"ScriptedProvider_{source_id}"
    return ScriptedProvider
