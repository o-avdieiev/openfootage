"""Pixabay videos (``pixabay.com/api/videos/``) and images (``pixabay.com/api/``), API key in the ``key`` parameter.

Every upload is under the Pixabay Content License, so rights are a platform default. The API asks clients to cache
responses for 24 hours and allows 100 requests per 60 seconds per key; only the first 500 hits of a query are
reachable (``totalHits``). Both lanes share the key, the paging rules and the politeness bucket.

Images: without approved full API access the largest file is ``largeImageURL`` (at most 1280 px on the long side) on
``pixabay.com/get/…``; these URLs are temporary (valid for 24 hours) and Pixabay forbids permanent hotlinking, so
items are downloaded, never linked. Image clip ids are ``image-<id>`` (Pixabay video and image ids are separate
number spaces); video ids stay bare numbers.
"""

import re
from typing import ClassVar, Final

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, HttpStatusError, parse_url, url_allowed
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

API: Final = "https://pixabay.com/api/videos/"
IMAGE_API: Final = "https://pixabay.com/api/"
IMAGE_ID_PREFIX: Final = "image-"
ENV_VAR: Final = "OPENFOOTAGE_PIXABAY_API_KEY"
SOURCE_NAME: Final = "Pixabay"
RESULT_CAP: Final = 500  # verified live: totalHits never exceeds 500; pages starting past it answer HTTP 400
MIN_PAGE_SIZE: Final = 3  # verified live: per_page=2 answers HTTP 400 '"per_page" is out of valid range'
QUERY_MAX: Final = 100  # verified live: a longer q answers HTTP 400
CACHE_TTL_S: Final = 86_400.0  # the API terms require caching responses for 24 hours
DESCRIPTION_MAX: Final = 500
STATEMENT: Final = (
    "Pixabay Content License: free commercial use; no standalone redistribution or sale, no trademark use on goods, "
    "no deceptive or offensive use of depicted people."
)
AI_GENERATED_NOTE: Final = " Pixabay marks this {kind} as AI-generated."
LARGE_IMAGE_MAX: Final = 1280  # largeImageURL: "maximum width/height of 1280px" (API docs)

_CAVEATS: Final = frozenset({Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT})
_RENDITION_ORDER: Final = ("large", "medium", "small", "tiny")
_HEADING_SUFFIX_RE: Final = re.compile(r"\s*\bvideo\s*$", re.IGNORECASE)
# Image headings end in their type, sometimes after a comma: "… photo", "…, illustration", "… Illustration".
_IMAGE_HEADING_SUFFIX_RE: Final = re.compile(r"[\s,]*\b(?:photo|illustration|vector|image)\s*$", re.IGNORECASE)
_DATE_RE: Final = re.compile(r"/video/(\d{4})/(\d{2})/(\d{2})/")
_IMAGE_DATE_RE: Final = re.compile(r"/photo/(\d{4})/(\d{2})/(\d{2})/")
_IMAGE_EXTENSIONS: Final = {"jpg": "jpg", "jpeg": "jpg", "png": "png"}
_IMAGE_HOSTS: Final = frozenset({"pixabay.com", "cdn.pixabay.com"})
_ORIENTATIONS: Final = {"landscape": "horizontal", "portrait": "vertical"}  # Pixabay has no square filter
_REJECTED_KEY_STATUSES: Final = frozenset({401, 403})
_BAD_KEY: Final = "invalid or missing api key"
_NO_SUCH_ITEM: Final = "does not exist"


class _PixabayFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str = ""
    width: int = 0
    height: int = 0
    size: int = 0
    thumbnail: str = ""


class _PixabayHit(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    pageURL: str | None = None
    tags: str = ""
    duration: float | None = None
    videos: dict[str, _PixabayFile] = {}
    user: str | None = None
    heading: str | None = None
    description: str | None = None
    isAiGenerated: bool = False
    # image fields
    previewURL: str | None = None
    webformatURL: str | None = None
    webformatWidth: int = 0
    webformatHeight: int = 0
    largeImageURL: str | None = None
    imageWidth: int = 0
    imageHeight: int = 0


def _has_hits(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("hits"), list)


def truncate_query(query: str) -> str:
    """Fit ``q`` into Pixabay's 100-character limit, cutting at the last word boundary when there is one."""
    text = " ".join(query.split())
    if len(text) <= QUERY_MAX:
        return text
    cut = text[: QUERY_MAX + 1].rsplit(" ", 1)[0] if " " in text[: QUERY_MAX + 1] else ""
    return cut or text[:QUERY_MAX]


def _title(hit: _PixabayHit, media_type: MediaType = MediaType.VIDEO) -> str:
    suffix = _IMAGE_HEADING_SUFFIX_RE if media_type is MediaType.IMAGE else _HEADING_SUFFIX_RE
    heading = suffix.sub("", " ".join((hit.heading or "").split()))
    if heading:
        return heading
    tags = [tag.strip() for tag in hit.tags.split(",") if tag.strip()]
    if tags:
        return ", ".join(tag.title() for tag in tags[:3])
    return f"Pixabay {media_type.value} {hit.id}"


def _scaled(width: int, height: int, longest: int) -> tuple[int, int] | tuple[None, None]:
    """Frame of a rendition scaled to at most ``longest`` px on its long side (never upscaled); unknown sizes stay None."""
    if width <= 0 or height <= 0:
        return None, None
    scale = min(1.0, longest / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def _image_container(url: str) -> str | None:
    """``jpg``/``png`` from the URL's extension, or None for an HTTPS URL off Pixabay's hosts or another format."""
    parsed = parse_url(url)
    if parsed is None or parsed.scheme != "https" or parsed.host.lower() not in _IMAGE_HOSTS:
        return None
    return _IMAGE_EXTENSIONS.get(parsed.path.rsplit(".", 1)[-1].lower())


def _native_id(clip_id: str) -> tuple[MediaType, str]:
    if clip_id.startswith(IMAGE_ID_PREFIX):
        return MediaType.IMAGE, clip_id.removeprefix(IMAGE_ID_PREFIX)
    return MediaType.VIDEO, clip_id


class PixabayProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="pixabay",
        name="Pixabay",
        homepage="https://pixabay.com/videos/",
        terms_url="https://pixabay.com/service/terms/",
        license_summary="Pixabay Content License: free commercial use without attribution; no standalone resale",
        protocol_version=PROTOCOL_VERSION,
        requires_key=ENV_VAR,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=200,
        max_offset=RESULT_CAP,
        server_side_filters=frozenset({ServerFilter.MIN_HEIGHT, ServerFilter.MIN_WIDTH, ServerFilter.ORIENTATION}),
        max_concurrency=1,
        min_interval_s=0.7,
        timeout_s=None,
        download_host_suffixes=("cdn.pixabay.com", "pixabay.com"),  # pixabay.com serves the temporary /get/ image URLs
        clip_id_pattern=r"[1-9][0-9]{0,11}|image-[1-9][0-9]{0,11}",
        media_types=frozenset({MediaType.VIDEO, MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)
        self.__key = settings.api_key(ENV_VAR)

    def __repr__(self) -> str:
        return "PixabayProvider()"

    # --- requests ------------------------------------------------------------------------------------------------

    def _key(self) -> str:
        if self.__key is None:
            raise ProviderError(ErrorCode.MISSING_API_KEY, source=self.info.id, env_var=ENV_VAR)
        return self.__key

    async def _get(
        self,
        params: dict[str, str | int],
        deadline: float | None = None,
        *,
        url: str = API,
        refresh: bool = False,
    ) -> JsonValue:
        params = {"key": self._key(), **params}
        try:
            return await self._http.get_json(
                self.info.id,
                self._politeness,
                url,
                params=params,
                deadline=deadline,
                accept=_has_hits,
                error_body=True,
                cache_ttl_s=CACHE_TTL_S,
                refresh=refresh,
            )
        except HttpStatusError as exc:
            # Errors are plain text, and one status (400) means a bad key, an unknown image or a bad parameter.
            if exc.status in _REJECTED_KEY_STATUSES or (exc.status == 400 and _BAD_KEY in exc.text.lower()):
                raise ProviderError(ErrorCode.API_KEY_REJECTED, source=self.info.id, env_var=ENV_VAR) from None
            raise

    def _hits(self, body: JsonValue) -> list[JsonValue]:
        hits = body.get("hits") if isinstance(body, dict) else None
        if not isinstance(hits, list):  # pragma: no cover - accept=_has_hits already rejects such bodies
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        return hits

    # --- mapping -------------------------------------------------------------------------------------------------

    def _renditions(self, hit: _PixabayHit) -> tuple[Rendition, ...]:
        found: list[Rendition] = []
        for rendition_id in _RENDITION_ORDER:
            file = hit.videos.get(rendition_id)
            if file is None or not file.url or file.size <= 0 or not file.url.startswith("https://"):
                continue  # "large" is often empty
            if not url_allowed(file.url, self.info.download_host_suffixes):
                continue
            found.append(
                Rendition(
                    id=rendition_id,
                    url=file.url,
                    container="mp4",
                    width=file.width or None,
                    height=file.height or None,
                    bytes=file.size,
                )
            )
        return tuple(found)

    def _image_renditions(self, hit: _PixabayHit) -> tuple[Rendition, ...]:
        found: list[Rendition] = []
        large_w, large_h = _scaled(hit.imageWidth, hit.imageHeight, LARGE_IMAGE_MAX)
        candidates = (
            ("large", hit.largeImageURL, large_w, large_h),
            ("web", hit.webformatURL, hit.webformatWidth or None, hit.webformatHeight or None),
        )
        for rendition_id, url, width, height in candidates:
            container = _image_container(url) if url else None
            if url is None or container is None:
                continue
            found.append(Rendition(id=rendition_id, url=url, container=container, width=width, height=height))
        return tuple(found)

    def _license(self, hit: _PixabayHit, title: str, page_url: str, media_type: MediaType) -> License:
        parts = AttributionParts(title=title, author=(hit.user or "").strip() or None, source_name=SOURCE_NAME, page_url=page_url)
        ai_note = AI_GENERATED_NOTE.format(kind=media_type.value) if hit.isAiGenerated else ""
        return licenses.build_license(
            license_id=licenses.PIXABAY_LICENSE,
            basis=RightsBasis.PLATFORM_LICENSE,
            confidence=Confidence.SOURCE_DEFAULT,
            parts=parts,
            caveats=_CAVEATS | {Caveat.AI_GENERATED} if hit.isAiGenerated else _CAVEATS,
            source_statement=STATEMENT + ai_note,
        )

    def _clip(self, hit: _PixabayHit, media_type: MediaType = MediaType.VIDEO) -> Clip:
        if media_type is MediaType.IMAGE:
            return self._image_clip(hit)
        return self._video_clip(hit)

    def _image_clip(self, hit: _PixabayHit) -> Clip:
        clip_id = f"{IMAGE_ID_PREFIX}{hit.id}"
        title = _title(hit, MediaType.IMAGE)
        page_url = hit.pageURL if hit.pageURL and hit.pageURL.startswith("https://") else f"https://pixabay.com/photos/id-{hit.id}/"
        renditions = self._image_renditions(hit)
        largest = renditions[0] if renditions else None
        preview = hit.previewURL if hit.previewURL and hit.previewURL.startswith("https://") else None
        date = _IMAGE_DATE_RE.search(preview) if preview is not None else None
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=MediaType.IMAGE,
            unusable_reason=None if renditions else "no downloadable rendition",
            title=title,
            description=licenses.strip_html(hit.description or "", max_len=DESCRIPTION_MAX) or None,
            duration_s=None,
            width=largest.width if largest is not None else None,
            height=largest.height if largest is not None else None,
            thumbnail_url=preview,
            page_url=page_url,
            creator=(hit.user or "").strip() or None,
            date="-".join(date.groups()) if date is not None else None,
            license=self._license(hit, title, page_url, MediaType.IMAGE),
        )

    def _video_clip(self, hit: _PixabayHit) -> Clip:
        clip_id = str(hit.id)
        title = _title(hit)
        page_url = hit.pageURL if hit.pageURL and hit.pageURL.startswith("https://") else f"https://pixabay.com/videos/id-{clip_id}/"
        renditions = self._renditions(hit)
        largest = max(renditions, key=lambda r: (r.height or 0, r.width or 0), default=None)
        medium = hit.videos.get("medium")
        thumbs = [medium.thumbnail] if medium is not None else []
        thumbs += [hit.videos[r].thumbnail for r in _RENDITION_ORDER if r in hit.videos]
        thumbnail = next((t for t in thumbs if t.startswith("https://")), None)
        date = _DATE_RE.search(largest.url) if largest is not None else None
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            unusable_reason=None if renditions else "no downloadable rendition",
            title=title,
            description=licenses.strip_html(hit.description or "", max_len=DESCRIPTION_MAX) or None,
            duration_s=hit.duration,
            width=largest.width if largest is not None else None,
            height=largest.height if largest is not None else None,
            thumbnail_url=thumbnail,
            page_url=page_url,
            creator=(hit.user or "").strip() or None,
            date="-".join(date.groups()) if date is not None else None,
            license=self._license(hit, title, page_url, MediaType.VIDEO),
        )

    def _parse(self, raw: JsonValue) -> _PixabayHit | None:
        try:
            hit = _PixabayHit.model_validate(raw)
        except ValidationError:
            return None
        try:
            validate_clip_id(self.info, str(hit.id))
        except OpenFootageError:
            return None
        return hit

    # --- search --------------------------------------------------------------------------------------------------

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    @staticmethod
    def _params(request: ProviderSearch, page: int, page_size: int) -> dict[str, str | int]:
        params: dict[str, str | int] = {
            "q": truncate_query(request.query),
            "page": page,
            "per_page": page_size,
            "safesearch": "true",
        }
        filters = request.filters
        if filters.min_height:
            params["min_height"] = filters.min_height
        if request.media_type is MediaType.IMAGE:
            # image_type stays at its default "all": photos, illustrations and vectors (served as PNG/JPEG renders).
            if filters.min_width:
                params["min_width"] = filters.min_width
            if filters.orientation in _ORIENTATIONS:
                params["orientation"] = _ORIENTATIONS[filters.orientation]
        return params

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int) -> ProviderPage:
        start = (page - 1) * page_size
        if start >= RESULT_CAP:
            return self._deep_paging_page()
        url = IMAGE_API if request.media_type is MediaType.IMAGE else API
        body = await self._get(self._params(request, page, page_size), request.deadline, url=url)
        raw_hits = self._hits(body)[: RESULT_CAP - start]
        clips: list[Clip] = []
        for position, raw in enumerate(raw_hits):
            hit = self._parse(raw)
            clips.append(self._clip(hit, request.media_type) if hit is not None else unusable_clip(self.info, position, "unusable record"))
        total_hits = body.get("totalHits") if isinstance(body, dict) else None
        total = total_hits if isinstance(total_hits, int) and not isinstance(total_hits, bool) else None
        end = start + len(raw_hits)
        at_cap = end >= RESULT_CAP
        exhausted = len(raw_hits) < page_size or at_cap or (total is not None and end >= total)
        warnings = (ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning(),) if at_cap else ()
        return ProviderPage(clips=tuple(clips), native_count=len(raw_hits), exhausted=exhausted, total=total, warnings=warnings)

    async def search(self, request: ProviderSearch) -> ProviderPage:
        self._key()

        async def fetch(page: int, page_size: int) -> ProviderPage:
            return await self._fetch_page(request, page, page_size)

        size = min(request.size, self.info.max_page_size)
        window = await fetch_page_window(request.offset, max(size, MIN_PAGE_SIZE), fetch)
        if len(window.clips) <= size:
            return window
        # per_page has a minimum of 3: hand back only the requested records; the rest are still there upstream.
        return ProviderPage(clips=window.clips[:size], native_count=size, exhausted=False, total=window.total, warnings=window.warnings)

    # --- details -------------------------------------------------------------------------------------------------

    async def _details(self, clip_id: str, *, refresh: bool = False) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        media_type, native_id = _native_id(clip_id)
        is_image = media_type is MediaType.IMAGE
        not_found = ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        try:
            body = await self._get({"id": native_id}, url=IMAGE_API if is_image else API, refresh=refresh)
        except HttpStatusError as exc:
            # Verified live: an unknown video is 404 "[ERROR 404] Video #<id> does not exist.", an unknown image
            # 400 "[ERROR 400] Image #<id> does not exist.".
            if exc.status == 404 or (exc.status == 400 and _NO_SUCH_ITEM in exc.text.lower()):
                raise not_found from None
            raise
        for raw in self._hits(body):
            hit = self._parse(raw)
            if hit is not None and str(hit.id) == native_id:
                renditions = self._image_renditions(hit) if is_image else self._renditions(hit)
                return ClipDetails(clip=self._clip(hit, media_type), renditions=renditions)
        raise not_found

    async def details(self, clip_id: str) -> ClipDetails:
        return await self._details(clip_id)

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        # Image URLs expire after 24 hours, the lifetime of a cached answer, so a download asks again. Video URLs last.
        details = await self._details(clip_id, refresh=clip_id.startswith(IMAGE_ID_PREFIX))
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=details.clip.media_type)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = PixabayProvider
