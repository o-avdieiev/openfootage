"""Art Institute of Chicago artworks (``api.artic.edu``), keyless, still images only.

Search asks for public-domain works only (``query[term][is_public_domain]=true``): AIC releases the images of those
works under CC0, and every other image is limited to 843 px and stays under copyright. Rights are re-checked per item.
"""

import math
import re
from typing import ClassVar, Final
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, HttpStatusError, user_agent
from openfootage.licenses import AttributionParts
from openfootage.models import Clip, ClipDetails, Confidence, License, MediaType, Rendition, RightsBasis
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

API: Final = "https://api.artic.edu/api/v1/artworks"
IIIF: Final = "https://www.artic.edu/iiif/2"
SITE: Final = "https://www.artic.edu/artworks/"
SOURCE_NAME: Final = "Art Institute of Chicago"
# "no more than 1,000 records per search": a request past it answers HTTP 403 "Invalid number of results".
RESULT_CAP: Final = 1000
DEEP_PAGING_ERROR: Final = "Invalid number of results"
FIELDS: Final = "id,title,is_public_domain,image_id,artist_display,artist_title,date_display,copyright_notice,thumbnail,credit_line"
# IIIF widths AIC serves: 843 for every image (cached, the recommended size); up to 1686 for public-domain images.
PD_WIDTHS: Final = (843, 1200, 1686)
RESTRICTED_WIDTHS: Final = (843,)
_IMAGE_ID_RE: Final = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class _Thumbnail(BaseModel):
    model_config = ConfigDict(extra="ignore")

    width: int | None = None
    height: int | None = None
    alt_text: str | None = None


class _Artwork(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    title: str | None = None
    is_public_domain: bool | None = None
    image_id: str | None = None
    artist_display: str | None = None
    artist_title: str | None = None
    date_display: str | None = None
    copyright_notice: str | None = None
    credit_line: str | None = None
    thumbnail: _Thumbnail | None = None


def _has_data_list(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("data"), list)


def _has_data_object(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("data"), dict)


def _clean(text: str | None) -> str | None:
    return " ".join(text.split()) or None if text else None


def _positive(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def is_public_domain(artwork: _Artwork) -> bool:
    """Only an explicit ``is_public_domain: true`` without a copyright notice counts; anything else is restricted."""
    return artwork.is_public_domain is True and not (artwork.copyright_notice or "").strip()


def iiif_widths(artwork: _Artwork) -> tuple[int, ...]:
    """IIIF widths to offer: never wider than the image (AIC refuses to upscale), 843 px only for restricted works."""
    widths = PD_WIDTHS if is_public_domain(artwork) else RESTRICTED_WIDTHS
    width = _positive(artwork.thumbnail.width) if artwork.thumbnail else None
    if width is None:
        return widths[:1]
    fitting = tuple(w for w in widths if w <= width)
    return fitting or (width,)


class AicProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="aic",
        name=SOURCE_NAME,
        homepage="https://www.artic.edu",
        terms_url="https://www.artic.edu/open-access/public-api",
        license_summary="Public-domain artworks only; their images are released under CC0 (per-item is_public_domain flag)",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=100,
        max_offset=RESULT_CAP,
        server_side_filters=frozenset({ServerFilter.LICENSE}),
        max_concurrency=1,
        min_interval_s=1.0,  # anonymous limit: 60 requests per minute
        timeout_s=None,
        download_host_suffixes=("www.artic.edu",),
        clip_id_pattern=r"[1-9][0-9]{0,9}",
        media_types=frozenset({MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)
        # AIC asks API users to identify themselves with this header (project and optional contact).
        self._headers = {"AIC-User-Agent": user_agent(settings)}

    def _shape_error(self) -> ProviderError:
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    # --- mapping -------------------------------------------------------------------------------------------------

    def _license(self, artwork: _Artwork, parts: AttributionParts) -> License:
        if not is_public_domain(artwork):
            return licenses.unknown_license(parts, source_statement=_clean(artwork.copyright_notice))
        return licenses.build_license(
            license_id="CC0-1.0",
            basis=RightsBasis.CC0,
            confidence=Confidence.EXPLICIT_PER_ITEM,
            parts=parts,
            version="1.0",
            source_statement=_clean(artwork.credit_line),
        )

    def _clip(self, artwork: _Artwork) -> Clip | None:
        """Map one record; ``None`` when its id is unsafe (search then returns an ``unusable_clip`` placeholder)."""
        try:
            clip_id = validate_clip_id(self.info, str(artwork.id))
        except OpenFootageError:
            return None
        page_url = SITE + clip_id
        title = _clean(artwork.title) or f"Artwork {clip_id}"
        display = (artwork.artist_display or "").split("\n", 1)[0]
        creator = _clean(artwork.artist_title) or _clean(display)
        image_id = artwork.image_id if artwork.image_id and _IMAGE_ID_RE.match(artwork.image_id) else None
        thumbnail = artwork.thumbnail or _Thumbnail()
        parts = AttributionParts(title=title, author=creator, source_name=SOURCE_NAME, page_url=page_url)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=MediaType.IMAGE,
            unusable_reason=None if image_id else "no image",
            title=title,
            description=_clean(thumbnail.alt_text),
            width=_positive(thumbnail.width),
            height=_positive(thumbnail.height),
            thumbnail_url=f"{IIIF}/{image_id}/full/843,/0/default.jpg" if image_id else None,
            page_url=page_url,
            creator=creator,
            date=_clean(artwork.date_display),
            license=self._license(artwork, parts),
        )

    # --- search --------------------------------------------------------------------------------------------------

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int) -> ProviderPage:
        if page * page_size > RESULT_CAP:
            return self._deep_paging_page()
        params: dict[str, str | int] = {
            "q": " ".join(request.query.split()),
            "page": page,
            "limit": page_size,
            "fields": FIELDS,
            "query[term][is_public_domain]": "true",
        }
        try:
            body = await self._http.get_json(
                self.info.id,
                self._politeness,
                f"{API}/search",
                params=params,
                deadline=request.deadline,
                accept=_has_data_list,
                error_body=True,
                headers=self._headers,
            )
        except HttpStatusError as exc:
            if exc.status == 403 and isinstance(exc.body, dict) and exc.body.get("error") == DEEP_PAGING_ERROR:
                return self._deep_paging_page()
            raise
        if not isinstance(body, dict) or not isinstance(raw_items := body.get("data"), list):  # pragma: no cover - accept
            raise self._shape_error()
        clips: list[Clip] = []
        for position, raw in enumerate(raw_items):
            try:
                clip = self._clip(_Artwork.model_validate(raw))
            except ValidationError:
                clip = None
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        pagination = body.get("pagination")
        total = pagination.get("total") if isinstance(pagination, dict) else None
        total = total if isinstance(total, int) and not isinstance(total, bool) else None
        exhausted = len(raw_items) < page_size or (total is not None and page * page_size >= total)
        return ProviderPage(clips=tuple(clips), native_count=len(raw_items), exhausted=exhausted, total=total)

    async def search(self, request: ProviderSearch) -> ProviderPage:
        if request.offset >= RESULT_CAP:
            return self._deep_paging_page()

        async def fetch(page: int, page_size: int) -> ProviderPage:
            return await self._fetch_page(request, page, page_size)

        size = min(request.size, self.info.max_page_size, RESULT_CAP - request.offset)
        return await fetch_page_window(request.offset, size, fetch)

    # --- details -------------------------------------------------------------------------------------------------

    def _renditions(self, artwork: _Artwork) -> tuple[Rendition, ...]:
        image_id = artwork.image_id
        if not image_id or not _IMAGE_ID_RE.match(image_id):
            return ()
        width = _positive(artwork.thumbnail.width) if artwork.thumbnail else None
        height = _positive(artwork.thumbnail.height) if artwork.thumbnail else None
        renditions = []
        for w in iiif_widths(artwork):
            h = math.floor(w * height / width + 0.5) if width and height else None
            url = f"{IIIF}/{quote(image_id, safe='-')}/full/{w},/0/default.jpg"
            renditions.append(Rendition(id=f"w{w}", url=url, container="jpg", width=w, height=h))
        return tuple(renditions)

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        try:
            body = await self._http.get_json(
                self.info.id,
                self._politeness,
                f"{API}/{clip_id}",
                params={"fields": FIELDS},
                accept=_has_data_object,
                headers=self._headers,
            )
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            raise
        try:
            artwork = _Artwork.model_validate(body.get("data") if isinstance(body, dict) else None)
        except ValidationError:
            raise self._shape_error() from None
        clip = self._clip(artwork)
        if clip is None or clip.clip_id != clip_id:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return ClipDetails(clip=clip, renditions=self._renditions(artwork))

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=MediaType.IMAGE)
        # The image server answers 403 (a CDN challenge) without this header.
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container, headers=self._headers)


PROVIDER: Final[ProviderFactory] = AicProvider
