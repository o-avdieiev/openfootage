"""Unsplash photos (``api.unsplash.com``), keyed.

Built from the official API documentation (<https://unsplash.com/documentation>, read 2026-12-19) without a key:
not yet verified against the live API. Every free photo is under the Unsplash License; Unsplash+ (premium) photos are
not, so a premium flag makes the licence unknown. The API guidelines require hotlinking the returned image URLs
(keeping their ``ixid``) and triggering the photo's ``download_location`` for every download, which
``resolve_download`` does before handing out the URL.
"""

from typing import ClassVar, Final

import httpx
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
    ServerFilter,
    fetch_page_window,
    pick_rendition,
    unusable_clip,
    validate_clip_id,
    warn_if_unflagged,
)

API: Final = "https://api.unsplash.com"
SEARCH_URL: Final = f"{API}/search/photos"
PHOTO_URL: Final = f"{API}/photos/"
SITE: Final = "https://unsplash.com"
IMAGE_HOST: Final = "images.unsplash.com"
SOURCE_NAME: Final = "Unsplash"
KEY_ENV: Final = "OPENFOOTAGE_UNSPLASH_API_KEY"
SOURCE_STATEMENT: Final = (
    "Unsplash License: free to use, commercial included; no sale without significant modification; "
    "no compiling to replicate a similar or competing service."
)
PREMIUM_STATEMENT: Final = "Unsplash+ (premium) photo: not covered by the free Unsplash License."
NOT_MARKED_FREE: Final = "not marked as free (no premium flag, or not on the free image host)"
_CAVEATS: Final = frozenset({Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT})
_ORIENTATIONS: Final = {"landscape": "landscape", "portrait": "portrait", "square": "squarish"}
# Sized JPEG renditions built from ``urls.raw`` (Imgix parameters; ``ixid`` is kept as the guidelines require).
SIZED_WIDTHS: Final = (3840, 1920)
JPEG_QUALITY: Final = "85"


class _User(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    username: str | None = None


class _Urls(BaseModel):
    model_config = ConfigDict(extra="ignore")

    raw: str | None = None
    small: str | None = None
    thumb: str | None = None


class _Links(BaseModel):
    model_config = ConfigDict(extra="ignore")

    html: str | None = None
    download_location: str | None = None


class _Photo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    width: int | None = None
    height: int | None = None
    description: str | None = None
    alt_description: str | None = None
    created_at: str | None = None
    user: _User | None = None
    urls: _Urls | None = None
    links: _Links | None = None
    premium: bool | None = None
    plus: bool | None = None


def _has_results(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("results"), list)


def _is_photo(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("id"), str)


def _is_object(body: JsonValue) -> bool:
    return isinstance(body, dict)


def _positive_int(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def _clean(text: str | None) -> str | None:
    return " ".join((text or "").split()) or None


def _on_image_host(url: str | None) -> bool:
    return url is not None and url.startswith("https://") and url_allowed(url, (IMAGE_HOST,))


def is_premium(photo: _Photo) -> bool:
    return bool(photo.premium or photo.plus)


def is_marked_free(photo: _Photo) -> bool:
    """An explicit ``premium: false`` or ``plus: false`` and a file on the free image host (Unsplash+ uses another one)."""
    stated = photo.premium is False or photo.plus is False
    return stated and not is_premium(photo) and _on_image_host(photo.urls.raw if photo.urls else None)


def sized_url(raw: str, width: int | None) -> str:
    """A JPEG of ``raw`` at ``width`` pixels (full size when ``None``), keeping every existing parameter (``ixid``)."""
    params = {"fm": "jpg", "q": JPEG_QUALITY}
    if width is not None:
        params["w"] = str(width)
    return str(httpx.URL(raw).copy_merge_params(params))


class UnsplashProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="unsplash",
        name="Unsplash",
        homepage=SITE,
        terms_url="https://unsplash.com/api-terms",
        license_summary="Unsplash License: free commercial use and edits, API photos need a credit; no sale of unaltered copies",
        protocol_version=PROTOCOL_VERSION,
        requires_key=KEY_ENV,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=30,
        max_offset=None,
        server_side_filters=frozenset({ServerFilter.ORIENTATION}),
        max_concurrency=1,
        min_interval_s=1.0,
        timeout_s=None,
        download_host_suffixes=(IMAGE_HOST,),
        clip_id_pattern=r"[A-Za-z0-9_-]{6,32}",
        media_types=frozenset({MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)
        self._key = settings.api_key(KEY_ENV)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(key={'set' if self._key else 'unset'})"

    # --- requests ------------------------------------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        if self._key is None:
            raise ProviderError(ErrorCode.MISSING_API_KEY, source=self.info.id, env_var=KEY_ENV)
        return {"Authorization": f"Client-ID {self._key}", "Accept-Version": "v1"}

    def _status_error(self, exc: HttpStatusError, clip_id: str | None = None) -> ProviderError:
        if exc.status == 401:
            return ProviderError(ErrorCode.API_KEY_REJECTED, source=self.info.id, env_var=KEY_ENV)
        if exc.status == 403:
            # Unsplash answers an exhausted hourly quota with 403 "Rate Limit Exceeded".
            return ProviderError(ErrorCode.RATE_LIMITED, source=self.info.id)
        if exc.status == 404 and clip_id is not None:
            return ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return exc

    # --- mapping -------------------------------------------------------------------------------------------------

    def _license(self, photo: _Photo, title: str, creator: str | None, page_url: str) -> License:
        parts = AttributionParts(title=title, author=creator, source_name=SOURCE_NAME, page_url=page_url)
        if is_premium(photo):
            return licenses.unknown_license(parts, source_statement=PREMIUM_STATEMENT, caveats=_CAVEATS)
        if not is_marked_free(photo):
            return licenses.unknown_license(parts, source_statement=NOT_MARKED_FREE, caveats=_CAVEATS)
        return licenses.build_license(
            license_id=licenses.UNSPLASH_LICENSE,
            basis=RightsBasis.PLATFORM_LICENSE,
            confidence=Confidence.SOURCE_DEFAULT,
            parts=parts,
            caveats=_CAVEATS,
            source_statement=SOURCE_STATEMENT,
        )

    def _clip(self, photo: _Photo) -> Clip | None:
        """Map one record; ``None`` when its id is unsafe (search then returns an ``unusable_clip`` placeholder)."""
        try:
            clip_id = validate_clip_id(self.info, photo.id)
        except OpenFootageError:
            return None
        html = photo.links.html if photo.links else None
        page_url = html if html is not None and html.startswith(SITE + "/") else f"{SITE}/photos/{clip_id}"
        title = _clean(photo.description) or _clean(photo.alt_description) or f"Unsplash photo {clip_id}"
        creator = _clean(photo.user.name) or _clean(photo.user.username) if photo.user else None
        urls = photo.urls or _Urls()
        thumbnail = next((url for url in (urls.small, urls.thumb) if _on_image_host(url)), None)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=MediaType.IMAGE,
            unusable_reason=None if is_marked_free(photo) or is_premium(photo) else NOT_MARKED_FREE,
            title=title,
            width=_positive_int(photo.width),
            height=_positive_int(photo.height),
            thumbnail_url=thumbnail,
            page_url=page_url,
            creator=creator,
            date=(photo.created_at or "")[:10] or None,
            license=self._license(photo, title, creator, page_url),
        )

    def _search_clip(self, raw: JsonValue, position: int) -> Clip:
        try:
            photo = _Photo.model_validate(raw)
        except ValidationError:
            return unusable_clip(self.info, position, "unusable record")
        clip = self._clip(photo)
        if clip is None:
            return unusable_clip(self.info, position, "unusable record")
        if not _on_image_host(photo.urls.raw if photo.urls else None):
            return unusable_clip(self.info, position, "image host not allowlisted")
        return clip

    # --- search --------------------------------------------------------------------------------------------------

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int, headers: dict[str, str]) -> ProviderPage:
        params: dict[str, str | int] = {"query": request.query, "page": page, "per_page": page_size, "content_filter": "high"}
        orientation = request.filters.orientation
        if orientation is not None:
            params["orientation"] = _ORIENTATIONS[orientation]
        try:
            body = await self._http.get_json(
                self.info.id, self._politeness, SEARCH_URL, params=params, deadline=request.deadline, accept=_has_results, headers=headers
            )
        except HttpStatusError as exc:
            raise self._status_error(exc) from None
        if not isinstance(body, dict) or not isinstance(raw_results := body.get("results"), list):  # pragma: no cover - accept
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        clips = tuple(self._search_clip(raw, position) for position, raw in enumerate(raw_results))
        total, total_pages = body.get("total"), body.get("total_pages")
        last_page = isinstance(total_pages, int) and page >= total_pages
        return ProviderPage(
            clips=clips,
            native_count=len(raw_results),
            exhausted=last_page or len(raw_results) < page_size,
            total=total if isinstance(total, int) else None,
        )

    async def search(self, request: ProviderSearch) -> ProviderPage:
        headers = self._headers()

        async def fetch(page: int, page_size: int) -> ProviderPage:
            return await self._fetch_page(request, page, page_size, headers)

        page = await fetch_page_window(request.offset, min(request.size, self.info.max_page_size), fetch)
        return warn_if_unflagged(page, self.info.id, NOT_MARKED_FREE)

    # --- details -------------------------------------------------------------------------------------------------

    async def _photo(self, clip_id: str) -> _Photo:
        headers = self._headers()
        try:
            body = await self._http.get_json(self.info.id, self._politeness, f"{PHOTO_URL}{clip_id}", accept=_is_photo, headers=headers)
        except HttpStatusError as exc:
            raise self._status_error(exc, clip_id) from None
        try:
            photo = _Photo.model_validate(body)
        except ValidationError:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape") from None
        if photo.id != clip_id:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return photo

    @staticmethod
    def _renditions(photo: _Photo) -> tuple[Rendition, ...]:
        raw = photo.urls.raw if photo.urls else None
        if raw is None or not is_marked_free(photo):
            return ()
        width, height = _positive_int(photo.width), _positive_int(photo.height)
        renditions = [Rendition(id="full", url=sized_url(raw, None), container="jpg", width=width, height=height)]
        for target in SIZED_WIDTHS:
            if width is not None and width > target:
                scaled = round(height * target / width) if height is not None else None
                renditions.append(Rendition(id=f"w{target}", url=sized_url(raw, target), container="jpg", width=target, height=scaled))
        return tuple(renditions)

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        photo = await self._photo(clip_id)
        clip = self._clip(photo)
        if clip is None:  # pragma: no cover - the id was validated above
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return ClipDetails(clip=clip, renditions=self._renditions(photo))

    async def _track_download(self, photo: _Photo) -> None:
        """Trigger the photo's download endpoint, as the API guidelines require for every download (counts toward quota)."""
        location = photo.links.download_location if photo.links else None
        if location is None or not location.startswith(PHOTO_URL):
            location = f"{PHOTO_URL}{photo.id}/download"
        try:
            await self._http.get_json(self.info.id, self._politeness, location, accept=_is_object, headers=self._headers(), cache_ttl_s=0)
        except HttpStatusError as exc:
            raise self._status_error(exc, photo.id) from None

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        clip_id = validate_clip_id(self.info, clip_id)
        photo = await self._photo(clip_id)
        chosen = pick_rendition(self._renditions(photo), rendition, source=self.info.id, media_type=MediaType.IMAGE)
        await self._track_download(photo)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = UnsplashProvider
