"""Cleveland Museum of Art Open Access (``openaccess-api.clevelandart.org``), keyless, still images only.

Search asks for CC0 works with images only (``cc0=1&has_image=1``). Rights are re-checked per item: only
``share_license_status == "CC0"`` without a copyright statement is CC0; anything else is unknown.
"""

import re
from typing import ClassVar, Final

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, HttpStatusError, host_allowed
from openfootage.licenses import AttributionParts
from openfootage.models import Clip, ClipDetails, Confidence, License, MediaType, Rendition, RightsBasis
from openfootage.providers.base import (
    IMAGE_CONTAINERS,
    PROTOCOL_VERSION,
    DownloadTarget,
    Paging,
    ProviderFactory,
    ProviderInfo,
    ProviderPage,
    ProviderSearch,
    ServerFilter,
    pick_rendition,
    unusable_clip,
    validate_clip_id,
)

API: Final = "https://openaccess-api.clevelandart.org/api/artworks/"
SITE: Final = "https://clevelandart.org/art/"
SOURCE_NAME: Final = "Cleveland Museum of Art"
FIELDS: Final = "id,accession_number,title,url,images,share_license_status,copyright,creditline,creators,creation_date,type"
# web ~900 px JPEG, print ~3400 px JPEG, full = TIFF master (explicit rendition id only).
IMAGE_KINDS: Final = ("web", "print", "full")
_EXTENSION_RE: Final = re.compile(r"\.([A-Za-z0-9]{2,5})$")


class _Image(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str | None = None
    width: int | None = None
    height: int | None = None
    filesize: int | None = None
    filename: str | None = None


class _Creator(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    description: str | None = None


class _Artwork(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: int
    accession_number: str | None = None
    share_license_status: str | None = None
    title: str | None = None
    url: str | None = None
    copyright: str | None = None
    creditline: str | None = None
    creators: list[JsonValue] | None = None
    images: dict[str, JsonValue] | None = None
    creation_date: str | None = None


def _has_data_list(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("data"), list)


def _has_data_object(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("data"), dict)


def _clean(text: str | None) -> str | None:
    return " ".join(text.split()) or None if text else None


def _positive(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def is_cc0(artwork: _Artwork) -> bool:
    """Only an explicit ``CC0`` status without a copyright statement counts; anything else is restricted."""
    return (artwork.share_license_status or "").strip() == "CC0" and not (artwork.copyright or "").strip()


class ClevelandProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="cleveland",
        name=SOURCE_NAME,
        homepage="https://www.clevelandart.org",
        terms_url="https://openaccess-api.clevelandart.org/",
        license_summary="CC0 Open Access artworks only (per-item share_license_status)",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.OFFSET,
        max_page_size=100,
        max_offset=None,  # skip=41,900 of 41,907 answered normally on 2026-12-19
        server_side_filters=frozenset({ServerFilter.LICENSE}),
        max_concurrency=1,
        min_interval_s=0.5,
        timeout_s=None,
        download_host_suffixes=("openaccess-cdn.clevelandart.org",),
        clip_id_pattern=r"[1-9][0-9]{0,9}",
        media_types=frozenset({MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    def _shape_error(self) -> ProviderError:
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")

    # --- mapping -------------------------------------------------------------------------------------------------

    def _renditions(self, artwork: _Artwork) -> tuple[Rendition, ...]:
        renditions: list[Rendition] = []
        for kind in IMAGE_KINDS:
            try:
                image = _Image.model_validate((artwork.images or {}).get(kind))
            except ValidationError:
                continue
            if not image.url or not host_allowed(httpx.URL(image.url), self.info.download_host_suffixes):
                continue
            match = _EXTENSION_RE.search(image.filename or image.url.split("?", 1)[0])
            container = match.group(1).lower() if match else ""
            if container not in IMAGE_CONTAINERS:
                continue
            renditions.append(
                Rendition(
                    id=kind,
                    url=image.url,
                    container=container,
                    width=_positive(image.width),
                    height=_positive(image.height),
                    bytes=_positive(image.filesize),
                )
            )
        return tuple(renditions)

    def _license(self, artwork: _Artwork, parts: AttributionParts) -> License:
        if not is_cc0(artwork):
            statement = _clean(artwork.copyright) or _clean(artwork.share_license_status)
            return licenses.unknown_license(parts, source_statement=statement)
        return licenses.build_license(
            license_id="CC0-1.0",
            basis=RightsBasis.CC0,
            confidence=Confidence.EXPLICIT_PER_ITEM,
            parts=parts,
            version="1.0",
            source_statement=_clean(artwork.creditline),
        )

    def _creator(self, artwork: _Artwork) -> str | None:
        for raw in artwork.creators or []:
            try:
                creator = _Creator.model_validate(raw)
            except ValidationError:
                continue
            name = _clean(creator.name) or _clean(creator.description)
            if name:
                return name
        return None

    def _clip(self, artwork: _Artwork) -> Clip | None:
        """Map one record; ``None`` when its id is unsafe (search then returns an ``unusable_clip`` placeholder)."""
        try:
            clip_id = validate_clip_id(self.info, str(artwork.id))
        except OpenFootageError:
            return None
        url = artwork.url or ""
        page_url = url if url.startswith(SITE) else f"https://clevelandart.org/art/{clip_id}"
        title = _clean(artwork.title) or f"Artwork {clip_id}"
        creator = self._creator(artwork)
        renditions = self._renditions(artwork)
        by_id = {r.id: r for r in renditions}
        frame = by_id.get("print") or by_id.get("web")
        parts = AttributionParts(title=title, author=creator, source_name=SOURCE_NAME, page_url=page_url)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=MediaType.IMAGE,
            unusable_reason=None if frame is not None else "no image",
            title=title,
            width=frame.width if frame else None,
            height=frame.height if frame else None,
            thumbnail_url=by_id["web"].url if "web" in by_id else None,
            page_url=page_url,
            creator=creator,
            date=_clean(artwork.creation_date),
            license=self._license(artwork, parts),
        )

    # --- search --------------------------------------------------------------------------------------------------

    async def search(self, request: ProviderSearch) -> ProviderPage:
        size = min(request.size, self.info.max_page_size)
        params: dict[str, str | int] = {
            "q": " ".join(request.query.split()),
            "cc0": 1,
            "has_image": 1,
            "limit": size,
            "skip": request.offset,
            "fields": FIELDS,
        }
        body = await self._http.get_json(
            self.info.id, self._politeness, API, params=params, deadline=request.deadline, accept=_has_data_list
        )
        if not isinstance(body, dict) or not isinstance(raw_items := body.get("data"), list):  # pragma: no cover - accept
            raise self._shape_error()
        clips: list[Clip] = []
        for position, raw in enumerate(raw_items):
            try:
                clip = self._clip(_Artwork.model_validate(raw))
            except ValidationError:
                clip = None
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        info = body.get("info")
        total = info.get("total") if isinstance(info, dict) else None
        total = total if isinstance(total, int) and not isinstance(total, bool) else None
        native = len(raw_items)
        exhausted = native < size or (total is not None and request.offset + native >= total)
        return ProviderPage(clips=tuple(clips), native_count=native, exhausted=exhausted, total=total)

    # --- details -------------------------------------------------------------------------------------------------

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        try:
            body = await self._http.get_json(
                self.info.id, self._politeness, f"{API}{clip_id}", params={"fields": FIELDS}, accept=_has_data_object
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
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = ClevelandProvider
