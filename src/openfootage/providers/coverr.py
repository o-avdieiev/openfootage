"""Coverr videos (``api.coverr.co``), keyed, video only.

Built from the official API documentation (<https://api.coverr.co/docs/>) without a key: not yet verified against the
live API. Every free upload is under the Coverr License, so rights are a platform default; the free (Demo) API tier
adds one credit per post, so the licence requires attribution. Premium and sponsored items are never covered.
"""

import re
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
    fetch_page_window,
    pick_rendition,
    unusable_clip,
    validate_clip_id,
    warn_if_unflagged,
)

API: Final = "https://api.coverr.co/videos"
SITE: Final = "https://coverr.co/videos/"
SOURCE_NAME: Final = "Coverr"
KEY_ENV: Final = "OPENFOOTAGE_COVERR_API_KEY"
# Free items only: premium files are watermarked previews without a premium key and "not licensed for any use".
FREE_ONLY_FILTER: Final = "is_premium:false"
SOURCE_STATEMENT: Final = (
    "Coverr License: free for commercial use; free API tier: one 'Videos by Coverr (coverr.co)' credit per post "
    "(description, not on screen); no resale or re-upload as-is; no Content ID claims; no competing library; no AI training."
)
NOT_MARKED_FREE: Final = "not marked as free (is_premium is missing)"
_CAVEATS: Final = frozenset({Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT})
# Flags that take an item out of the Coverr License: premium (watermarked without a premium key) and partner items
# ("Sponsored by" Shutterstock, iStock, PremiumBeat). The sponsored field name is not documented, so every candidate
# name counts.
_RESTRICTIVE_FLAGS: Final = ("is_premium", "premium", "is_sponsored", "sponsored", "sponsor", "is_partner", "partner")
_SLUG_RE: Final = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class _Urls(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mp4: str | None = None
    mp4_preview: str | None = None
    mp4_download: str | None = None


class _Video(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str
    title: str | None = None
    description: str | None = None
    slug: str | None = None
    thumbnail: str | None = None
    poster: str | None = None
    duration: float | None = None
    max_width: int | None = None
    max_height: int | None = None
    published_at: str | None = None
    is_ai_generated: bool | None = None
    urls: _Urls | None = None


def _has_hits(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("hits"), list)


def _is_video(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("id"), str)


def _clean(text: str | None) -> str | None:
    return " ".join(text.split()) or None if text else None


def _positive_int(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def restrictive_flag(video: _Video) -> str | None:
    """The first premium or sponsored flag set on the item (``None`` when it carries none)."""
    extra = video.model_extra or {}
    for name in _RESTRICTIVE_FLAGS:
        value = extra.get(name)
        if value not in (None, False, "", 0, "false"):
            return name
    return None


def is_marked_free(video: _Video) -> bool:
    """Only an explicit ``is_premium: false`` says that the Coverr License applies; an absent flag proves nothing."""
    return (video.model_extra or {}).get("is_premium") is False and restrictive_flag(video) is None


class CoverrProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="coverr",
        name=SOURCE_NAME,
        homepage="https://coverr.co",
        terms_url="https://coverr.co/license",
        license_summary="Coverr License: free commercial use; free API tier needs one credit link per post; premium/sponsored excluded",
        protocol_version=PROTOCOL_VERSION,
        requires_key=KEY_ENV,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=50,  # undocumented cap (default 20); [verify with key]
        max_offset=None,
        max_concurrency=1,
        min_interval_s=1.0,  # Demo keys: 50 requests per hour
        timeout_s=None,
        download_host_suffixes=("storage.coverr.co",),
        clip_id_pattern=r"[A-Za-z0-9_-]{6,32}",
        media_types=frozenset({MediaType.VIDEO}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)
        self.__key = settings.api_key(KEY_ENV)

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"

    def _headers(self) -> dict[str, str]:
        if self.__key is None:
            raise ProviderError(ErrorCode.MISSING_API_KEY, source=self.info.id, env_var=KEY_ENV)
        return {"x-api-key": self.__key}

    def _rejected(self) -> ProviderError:
        return ProviderError(ErrorCode.API_KEY_REJECTED, source=self.info.id, env_var=KEY_ENV)

    def _shape_error(self) -> ProviderError:
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")

    # --- mapping -------------------------------------------------------------------------------------------------

    def _https(self, url: str | None) -> str | None:
        return url if url and url_allowed(url, self.info.download_host_suffixes) else None

    def _license(self, video: _Video, parts: AttributionParts) -> License:
        caveats = set(_CAVEATS)
        if video.is_ai_generated is True:
            caveats.add(Caveat.AI_GENERATED)
        flag = restrictive_flag(video)
        if flag is not None:
            statement = f"{flag}: premium or sponsored items are not covered by the Coverr License"
            return licenses.unknown_license(parts, source_statement=statement, caveats=caveats - _CAVEATS)
        if not is_marked_free(video):
            return licenses.unknown_license(parts, source_statement=NOT_MARKED_FREE, caveats=caveats - _CAVEATS)
        return licenses.build_license(
            license_id=licenses.COVERR_LICENSE,
            basis=RightsBasis.PLATFORM_LICENSE,
            confidence=Confidence.SOURCE_DEFAULT,
            parts=parts,
            caveats=caveats,
            source_statement=SOURCE_STATEMENT,
        )

    def _clip(self, video: _Video) -> Clip | None:
        """Map one record; ``None`` when its id is unsafe (search then returns an ``unusable_clip`` placeholder)."""
        try:
            clip_id = validate_clip_id(self.info, video.id)
        except OpenFootageError:
            return None
        slug = video.slug if video.slug and _SLUG_RE.match(video.slug) else None
        page_url = SITE + (slug or quote(clip_id, safe=""))
        title = _clean(video.title) or f"Coverr video {clip_id}"
        parts = AttributionParts(title=title, author=None, source_name=SOURCE_NAME, page_url=page_url)
        duration = video.duration if video.duration is not None and video.duration > 0 else None
        unmarked = restrictive_flag(video) is None and not is_marked_free(video)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            unusable_reason=NOT_MARKED_FREE if unmarked else None,
            title=title,
            description=_clean(video.description),
            duration_s=duration,
            width=_positive_int(video.max_width),
            height=_positive_int(video.max_height),
            thumbnail_url=self._https(video.thumbnail) or self._https(video.poster),
            page_url=page_url,
            date=(video.published_at or "")[:10] or None,
            license=self._license(video, parts),
        )

    @staticmethod
    def _parse(raw: JsonValue) -> _Video | None:
        try:
            return _Video.model_validate(raw)
        except ValidationError:
            return None

    # --- search --------------------------------------------------------------------------------------------------

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int, headers: dict[str, str]) -> ProviderPage:
        params: dict[str, str | int] = {
            "query": " ".join(request.query.split()),
            "page": page - 1,  # zero-based
            "page_size": page_size,
            "filter": FREE_ONLY_FILTER,
        }
        try:
            body = await self._http.get_json(
                self.info.id, self._politeness, API, params=params, deadline=request.deadline, accept=_has_hits, headers=headers
            )
        except HttpStatusError as exc:
            if exc.status in (401, 403):
                raise self._rejected() from None
            raise
        if not isinstance(body, dict) or not isinstance(raw_hits := body.get("hits"), list):  # pragma: no cover - accept
            raise self._shape_error()
        clips: list[Clip] = []
        for position, raw in enumerate(raw_hits):
            video = self._parse(raw)
            clip = self._clip(video) if video is not None else None
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        total, pages = body.get("total"), body.get("pages")
        total = total if isinstance(total, int) and not isinstance(total, bool) else None
        last_page = isinstance(pages, int) and not isinstance(pages, bool) and page >= pages
        return ProviderPage(clips=tuple(clips), native_count=len(raw_hits), exhausted=last_page or len(raw_hits) < page_size, total=total)

    async def search(self, request: ProviderSearch) -> ProviderPage:
        headers = self._headers()

        async def fetch(page: int, page_size: int) -> ProviderPage:
            return await self._fetch_page(request, page, page_size, headers)

        page = await fetch_page_window(request.offset, min(request.size, self.info.max_page_size), fetch)
        return warn_if_unflagged(page, self.info.id, NOT_MARKED_FREE)

    # --- details -------------------------------------------------------------------------------------------------

    def _renditions(self, video: _Video) -> tuple[Rendition, ...]:
        urls = video.urls or _Urls()
        renditions: list[Rendition] = []
        # mp4_download serves the same file as mp4 with a Content-Disposition header (Coverr then counts the download).
        full = self._https(urls.mp4_download) or self._https(urls.mp4)
        if full is not None:
            width, height = _positive_int(video.max_width), _positive_int(video.max_height)
            renditions.append(Rendition(id="mp4", url=full, container="mp4", width=width, height=height))
        preview = self._https(urls.mp4_preview)
        if preview is not None:
            renditions.append(Rendition(id="preview", url=preview, container="mp4"))
        return tuple(renditions)

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        headers = self._headers()
        try:
            body = await self._http.get_json(
                self.info.id, self._politeness, f"{API}/{quote(clip_id, safe='')}", accept=_is_video, headers=headers
            )
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            if exc.status in (401, 403):
                raise self._rejected() from None
            raise
        video = self._parse(body)
        if video is None:
            raise self._shape_error()
        clip = self._clip(video)
        if clip is None or clip.clip_id != clip_id:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        # Premium, sponsored and unmarked files are not licensed (watermarked previews or partner terms): offer none.
        renditions = self._renditions(video) if is_marked_free(video) else ()
        return ClipDetails(clip=clip, renditions=renditions)

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = CoverrProvider
