"""Pexels videos (``api.pexels.com``), keyed.

Built from the official API documentation (<https://www.pexels.com/api/documentation/>) while new key issuance was
paused: not yet verified against the live API. Every upload is under the Pexels License, so rights are a platform
default with the site's own limits carried as caveats and the source statement.
"""

import re
from typing import ClassVar, Final
from urllib.parse import unquote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, HttpStatusError, host_allowed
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
)

API: Final = "https://api.pexels.com/v1/videos"  # the documented path; the legacy "/videos/..." is deprecated
SITE: Final = "https://www.pexels.com"
SOURCE_NAME: Final = "Pexels"
KEY_ENV: Final = "OPENFOOTAGE_PEXELS_API_KEY"
SOURCE_STATEMENT: Final = (
    "Pexels License: free to use; no sale of unaltered copies, no use of identifiable people in a bad light, no implied endorsement."
)
_CAVEATS: Final = frozenset({Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT})
# Pexels "size" is a minimum: large = 4K, medium = Full HD, small = HD. Largest tier the requested height allows.
_SIZE_TIERS: Final = ((2160, "large"), (1080, "medium"), (720, "small"))
_CONTAINERS: Final = {"video/mp4": "mp4", "video/quicktime": "mov", "video/webm": "webm"}
_VIDEO_PATH_RE: Final = re.compile(r"^/video/([^/]+)/?$")


class _PexelsUser(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None


class _PexelsFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int | None = None
    quality: str | None = None
    file_type: str | None = None
    width: int | None = None
    height: int | None = None
    link: str | None = None


class _PexelsPicture(BaseModel):
    model_config = ConfigDict(extra="ignore")

    picture: str | None = None


class _PexelsVideo(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    width: int | None = None
    height: int | None = None
    url: str | None = None
    image: str | None = None
    duration: float | None = None
    user: _PexelsUser | None = None
    video_files: list[JsonValue] = []
    video_pictures: list[JsonValue] = []


def _has_videos(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("videos"), list)


def _is_video(body: JsonValue) -> bool:
    return isinstance(body, dict) and "id" in body


def _positive(value: float | None) -> float | None:
    return value if value is not None and value > 0 else None


def _positive_int(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def _site_url(url: str | None) -> bool:
    return url is not None and url.startswith(SITE + "/")


def title_from_url(url: str | None, clip_id: str) -> str | None:
    """Pexels has no title field: ``/video/<slug>-<id>/`` gives ``Slug words``; ``None`` without a usable slug."""
    if not _site_url(url):
        return None
    match = _VIDEO_PATH_RE.match(urlsplit(url or "").path)
    if match is None:
        return None
    slug = unquote(match.group(1)).removesuffix(clip_id).strip("-")
    words = " ".join(slug.replace("-", " ").split())
    return words[:1].upper() + words[1:] if words else None


def _container(file: _PexelsFile) -> str:
    container = _CONTAINERS.get((file.file_type or "").lower())
    if container is not None:
        return container
    suffix = urlsplit(file.link or "").path.rsplit("/", 1)[-1].rpartition(".")[2].lower()
    return suffix if suffix in _CONTAINERS.values() else "mp4"


class PexelsProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="pexels",
        name="Pexels",
        homepage="https://www.pexels.com",
        terms_url="https://www.pexels.com/api/documentation/#guidelines",
        license_summary="Pexels License: free commercial use and edits, no attribution; no resale of unaltered copies, people limits",
        protocol_version=PROTOCOL_VERSION,
        requires_key=KEY_ENV,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=80,
        max_offset=None,
        server_side_filters=frozenset({ServerFilter.MIN_HEIGHT}),
        max_concurrency=1,
        min_interval_s=1.0,
        timeout_s=None,
        download_host_suffixes=("videos.pexels.com",),
        clip_id_pattern=r"[1-9][0-9]{0,11}",
        media_types=frozenset({MediaType.VIDEO}),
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
        return {"Authorization": self._key}

    def _rejected(self) -> ProviderError:
        return ProviderError(ErrorCode.API_KEY_REJECTED, source=self.info.id, env_var=KEY_ENV)

    # --- mapping -------------------------------------------------------------------------------------------------

    def _license(self, title: str, author: str | None, page_url: str) -> License:
        parts = AttributionParts(title=title, author=author, source_name=SOURCE_NAME, page_url=page_url)
        return licenses.build_license(
            license_id=licenses.PEXELS_LICENSE,
            basis=RightsBasis.PLATFORM_LICENSE,
            confidence=Confidence.SOURCE_DEFAULT,
            parts=parts,
            caveats=_CAVEATS,
            source_statement=SOURCE_STATEMENT,
        )

    def _thumbnail(self, video: _PexelsVideo) -> str | None:
        candidates = [video.image]
        for raw in video.video_pictures:
            try:
                candidates.append(_PexelsPicture.model_validate(raw).picture)
            except ValidationError:
                continue
        return next((url for url in candidates if url is not None and url.startswith("https://")), None)

    def _clip(self, video: _PexelsVideo) -> Clip | None:
        """Map one record; ``None`` when its id is unsafe (search then returns an ``unusable_clip`` placeholder)."""
        try:
            clip_id = validate_clip_id(self.info, str(video.id))
        except OpenFootageError:
            return None
        page_url = video.url if video.url is not None and _site_url(video.url) else f"{SITE}/video/{clip_id}/"
        title = title_from_url(video.url, clip_id) or f"Pexels video {clip_id}"
        creator = (" ".join((video.user.name or "").split()) or None) if video.user else None
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            title=title,
            duration_s=_positive(video.duration),
            width=_positive_int(video.width),
            height=_positive_int(video.height),
            thumbnail_url=self._thumbnail(video),
            page_url=page_url,
            creator=creator,
            license=self._license(title, creator, page_url),
        )

    @staticmethod
    def _parse(raw: JsonValue) -> _PexelsVideo | None:
        try:
            return _PexelsVideo.model_validate(raw)
        except ValidationError:
            return None

    # --- search --------------------------------------------------------------------------------------------------

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int, headers: dict[str, str]) -> ProviderPage:
        params: dict[str, str | int] = {"query": request.query, "page": page, "per_page": page_size}
        min_height = request.filters.min_height
        size = next((name for height, name in _SIZE_TIERS if min_height is not None and min_height >= height), None)
        if size is not None:
            params["size"] = size
        try:
            body = await self._http.get_json(
                self.info.id,
                self._politeness,
                f"{API}/search",
                params=params,
                deadline=request.deadline,
                accept=_has_videos,
                headers=headers,
            )
        except HttpStatusError as exc:
            if exc.status in (401, 403):
                raise self._rejected() from None
            raise
        if not isinstance(body, dict) or not isinstance(raw_videos := body.get("videos"), list):  # pragma: no cover - accept
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        clips: list[Clip] = []
        for position, raw in enumerate(raw_videos):
            video = self._parse(raw)
            clip = self._clip(video) if video is not None else None
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        total = body.get("total_results")
        return ProviderPage(
            clips=tuple(clips),
            native_count=len(raw_videos),
            exhausted=not body.get("next_page") or len(raw_videos) < page_size,
            total=total if isinstance(total, int) else None,
        )

    async def search(self, request: ProviderSearch) -> ProviderPage:
        headers = self._headers()

        async def fetch(page: int, page_size: int) -> ProviderPage:
            return await self._fetch_page(request, page, page_size, headers)

        return await fetch_page_window(request.offset, min(request.size, self.info.max_page_size), fetch)

    # --- details -------------------------------------------------------------------------------------------------

    def _renditions(self, video: _PexelsVideo) -> tuple[Rendition, ...]:
        found: dict[str, Rendition] = {}
        for index, raw in enumerate(video.video_files):
            try:
                file = _PexelsFile.model_validate(raw)
            except ValidationError:
                continue
            if file.link is None or not file.link.startswith("https://"):
                continue
            if not host_allowed(httpx.URL(file.link), self.info.download_host_suffixes):
                continue
            width, height = _positive_int(file.width), _positive_int(file.height)
            if file.id is not None:
                rendition_id = str(file.id)
            elif file.quality and width and height:
                rendition_id = f"{file.quality}-{width}x{height}"
            else:
                rendition_id = f"file-{index}"
            if rendition_id in found:
                continue
            found[rendition_id] = Rendition(id=rendition_id, url=file.link, container=_container(file), width=width, height=height)
        return tuple(found.values())

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        headers = self._headers()
        try:
            body = await self._http.get_json(self.info.id, self._politeness, f"{API}/videos/{clip_id}", accept=_is_video, headers=headers)
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            if exc.status in (401, 403):
                raise self._rejected() from None
            raise
        video = self._parse(body)
        if video is None:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        clip = self._clip(video)
        if clip is None or clip.clip_id != clip_id:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return ClipDetails(clip=clip, renditions=self._renditions(video))

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = PexelsProvider
