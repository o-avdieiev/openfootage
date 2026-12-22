"""Pexels videos and photos (``api.pexels.com``), keyed.

Built from the official API documentation (<https://www.pexels.com/api/documentation/>) while new key issuance was
paused: not yet verified against the live API. Every upload is under the Pexels License, so rights are a platform
default with the site's own limits carried as caveats and the source statement.

Photos (v0.3) come from ``/v1/search`` and ``/v1/photos/<id>``; their clip ids are ``photo-<id>`` because Pexels
photo and video ids are separate number spaces. Video ids stay bare numbers.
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
PHOTO_API: Final = "https://api.pexels.com/v1"
PHOTO_ID_PREFIX: Final = "photo-"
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
# Photo "size" is a minimum in megapixels: large = 24 MP (~6000 px wide), medium = 12 MP (~4000), small = 4 MP (~2400).
# A hint from ``min_width`` only: the service's own width filter still decides.
_PHOTO_SIZE_TIERS: Final = ((6000, "large"), (4000, "medium"), (2400, "small"))
_PATH_RE: Final = {kind: re.compile(rf"^/{kind}/([^/]+)/?$") for kind in ("video", "photo")}
_PHOTO_HOST: Final = "images.pexels.com"
_PHOTO_CONTAINERS: Final = {"jpg": "jpg", "jpeg": "jpg", "png": "png"}
# Renditions from ``src``, largest first, with the bounding box the documented imgix parameters scale into
# (``h``/``w`` times ``dpr``; ``None`` = unbounded). ``original`` is the upload itself.
_PHOTO_RENDITIONS: Final = (("original", None, None), ("large2x", 1880, 1300), ("large", 940, 650), ("medium", None, 350))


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


class _PexelsPhoto(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    width: int | None = None
    height: int | None = None
    url: str | None = None
    photographer: str | None = None
    alt: str | None = None
    src: dict[str, JsonValue] = {}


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


def _has_photos(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("photos"), list)


def _is_record(body: JsonValue) -> bool:
    return isinstance(body, dict) and "id" in body


def _positive(value: float | None) -> float | None:
    return value if value is not None and value > 0 else None


def _positive_int(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def _site_url(url: str | None) -> bool:
    return url is not None and url.startswith(SITE + "/")


def title_from_url(url: str | None, clip_id: str, *, kind: str = "video") -> str | None:
    """Videos have no title field: ``/<kind>/<slug>-<id>/`` gives ``Slug words``; ``None`` without a usable slug."""
    if not _site_url(url):
        return None
    match = _PATH_RE[kind].match(urlsplit(url or "").path)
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


def _photo_frame(width: int | None, height: int | None, box_w: int | None, box_h: int | None) -> tuple[int | None, int | None]:
    """The frame of a resized rendition: the photo scaled into the box (never upscaled); unknown when the photo's is."""
    if not width or not height:
        return None, None
    scale = min(1.0, *(limit / side for limit, side in ((box_w, width), (box_h, height)) if limit is not None))
    return max(1, round(width * scale)), max(1, round(height * scale))


def _photo_container(url: str) -> str | None:
    """``jpg``/``png`` for an HTTPS URL on images.pexels.com with that extension; None for anything else."""
    parsed = httpx.URL(url)
    if parsed.scheme != "https" or parsed.host.lower() != _PHOTO_HOST:
        return None
    return _PHOTO_CONTAINERS.get(parsed.path.rsplit(".", 1)[-1].lower())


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
        server_side_filters=frozenset({ServerFilter.MIN_HEIGHT, ServerFilter.MIN_WIDTH, ServerFilter.ORIENTATION}),
        max_concurrency=1,
        min_interval_s=1.0,
        timeout_s=None,
        download_host_suffixes=("videos.pexels.com", _PHOTO_HOST),
        clip_id_pattern=r"[1-9][0-9]{0,11}|photo-[1-9][0-9]{0,11}",
        media_types=frozenset({MediaType.VIDEO, MediaType.IMAGE}),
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

    @staticmethod
    def _parse_photo(raw: JsonValue) -> _PexelsPhoto | None:
        try:
            return _PexelsPhoto.model_validate(raw)
        except ValidationError:
            return None

    def _photo_renditions(self, photo: _PexelsPhoto) -> tuple[Rendition, ...]:
        found: list[Rendition] = []
        width, height = _positive_int(photo.width), _positive_int(photo.height)
        for rendition_id, box_w, box_h in _PHOTO_RENDITIONS:
            url = photo.src.get(rendition_id)
            container = _photo_container(url) if isinstance(url, str) else None
            if not isinstance(url, str) or container is None:
                continue
            frame_w, frame_h = (width, height) if rendition_id == "original" else _photo_frame(width, height, box_w, box_h)
            found.append(Rendition(id=rendition_id, url=url, container=container, width=frame_w, height=frame_h))
        return tuple(found)

    def _photo_clip(self, photo: _PexelsPhoto) -> Clip | None:
        """Map one photo; ``None`` when its id is unsafe (search then returns an ``unusable_clip`` placeholder)."""
        try:
            native_id = validate_clip_id(self.info, str(photo.id))
        except OpenFootageError:
            return None
        clip_id = PHOTO_ID_PREFIX + native_id
        page_url = photo.url if photo.url is not None and _site_url(photo.url) else f"{SITE}/photo/{native_id}/"
        alt = " ".join((photo.alt or "").split())
        title = alt or title_from_url(photo.url, native_id, kind="photo") or f"Pexels photo {native_id}"
        creator = " ".join((photo.photographer or "").split()) or None
        medium = photo.src.get("medium")
        thumbnail = medium if isinstance(medium, str) and _photo_container(medium) is not None else None
        renditions = self._photo_renditions(photo)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=MediaType.IMAGE,
            unusable_reason=None if renditions else "no downloadable rendition",
            title=title,
            width=_positive_int(photo.width),
            height=_positive_int(photo.height),
            thumbnail_url=thumbnail,
            page_url=page_url,
            creator=creator,
            license=self._license(title, creator, page_url),
        )

    # --- search --------------------------------------------------------------------------------------------------

    @staticmethod
    def _params(request: ProviderSearch, page: int, page_size: int) -> dict[str, str | int]:
        params: dict[str, str | int] = {"query": request.query, "page": page, "per_page": page_size}
        filters = request.filters
        if request.media_type is MediaType.IMAGE:
            min_width = filters.min_width
            size = next((name for width, name in _PHOTO_SIZE_TIERS if min_width is not None and min_width >= width), None)
            if filters.orientation is not None:
                params["orientation"] = filters.orientation  # the documented values are ours: landscape|portrait|square
        else:
            min_height = filters.min_height
            size = next((name for height, name in _SIZE_TIERS if min_height is not None and min_height >= height), None)
        if size is not None:
            params["size"] = size
        return params

    def _map(self, raw: JsonValue, media_type: MediaType) -> Clip | None:
        if media_type is MediaType.IMAGE:
            photo = self._parse_photo(raw)
            return self._photo_clip(photo) if photo is not None else None
        video = self._parse(raw)
        return self._clip(video) if video is not None else None

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int, headers: dict[str, str]) -> ProviderPage:
        is_image = request.media_type is MediaType.IMAGE
        items_key = "photos" if is_image else "videos"
        try:
            body = await self._http.get_json(
                self.info.id,
                self._politeness,
                f"{PHOTO_API}/search" if is_image else f"{API}/search",
                params=self._params(request, page, page_size),
                deadline=request.deadline,
                accept=_has_photos if is_image else _has_videos,
                headers=headers,
            )
        except HttpStatusError as exc:
            if exc.status in (401, 403):
                raise self._rejected() from None
            raise
        if not isinstance(body, dict) or not isinstance(raw_items := body.get(items_key), list):  # pragma: no cover - accept
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        clips: list[Clip] = []
        for position, raw in enumerate(raw_items):
            clip = self._map(raw, request.media_type)
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        total = body.get("total_results")
        return ProviderPage(
            clips=tuple(clips),
            native_count=len(raw_items),
            exhausted=not body.get("next_page") or len(raw_items) < page_size,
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
        if clip_id.startswith(PHOTO_ID_PREFIX):
            return await self._photo_details(clip_id)
        headers = self._headers()
        try:
            body = await self._http.get_json(self.info.id, self._politeness, f"{API}/videos/{clip_id}", accept=_is_record, headers=headers)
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

    async def _photo_details(self, clip_id: str) -> ClipDetails:
        native_id = clip_id.removeprefix(PHOTO_ID_PREFIX)
        headers = self._headers()
        try:
            body = await self._http.get_json(
                self.info.id, self._politeness, f"{PHOTO_API}/photos/{native_id}", accept=_is_record, headers=headers
            )
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            if exc.status in (401, 403):
                raise self._rejected() from None
            raise
        photo = self._parse_photo(body)
        if photo is None:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        clip = self._photo_clip(photo)
        if clip is None or clip.clip_id != clip_id:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return ClipDetails(clip=clip, renditions=self._photo_renditions(photo))

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=details.clip.media_type)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = PexelsProvider
