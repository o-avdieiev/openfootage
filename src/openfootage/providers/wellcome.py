"""Wellcome Collection images (``api.wellcomecollection.org/catalogue/v2/images``), keyless, still images only.

Every image carries its own licence on its digital locations (``pdm``, ``cc-0``, ``cc-by``, ``cc-by-nc``, ``inc``, …).
The licence is read per item; files come from the IIIF Image API on ``iiif.wellcomecollection.org``.
"""

import re
from typing import ClassVar, Final
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, HttpStatusError, host_allowed, parse_url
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

API: Final = "https://api.wellcomecollection.org/catalogue/v2/images"
SITE: Final = "https://wellcomecollection.org/works/"
IIIF_HOST: Final = "iiif.wellcomecollection.org"
SOURCE_NAME: Final = "Wellcome Collection"
# "Only the first 10000 images are available in the API" (HTTP 400 past it).
RESULT_CAP: Final = 10_000
DEEP_PAGING_TEXT: Final = "Only the first 10000 images"
# Licences that allow commercial use, sent upstream only when the caller wants commercially usable items.
COMMERCIAL_LICENSES: Final = "pdm,cc-0,cc-by"
# Smaller IIIF widths offered besides the full-size image, when the image is wider.
IIIF_WIDTHS: Final = (843, 1920)
_CC_IDS: Final = frozenset({"cc-by", "cc-by-sa", "cc-by-nd", "cc-by-nc", "cc-by-nc-sa", "cc-by-nc-nd"})
_WORK_ID_RE: Final = re.compile(r"^[a-z0-9]{6,16}$")
_IIIF_PATH_RE: Final = re.compile(r"^/image/([A-Za-z0-9._-]{1,200})/info\.json$")


class _Ref(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str | None = None
    label: str | None = None
    url: str | None = None


class _Access(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: _Ref | None = None


class _Location(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str | None = None
    credit: str | None = None
    license: _Ref | None = None
    accessConditions: list[_Access] = []
    locationType: _Ref | None = None


class _Contributor(BaseModel):
    model_config = ConfigDict(extra="ignore")

    agent: _Ref | None = None
    primary: bool | None = None


class _Source(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    title: str | None = None
    contributors: list[JsonValue] = []


class _Image(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    source: _Source
    locations: list[JsonValue] = []


class _Info(BaseModel):
    model_config = ConfigDict(extra="ignore")

    width: int | None = None
    height: int | None = None


def _is_result_list(body: JsonValue) -> bool:
    return isinstance(body, dict) and body.get("type") == "ResultList" and isinstance(body.get("results"), list)


def _is_image(body: JsonValue) -> bool:
    return isinstance(body, dict) and body.get("type") == "Image"


def _is_info(body: JsonValue) -> bool:
    return isinstance(body, dict) and "@id" in body


def _clean(text: str | None) -> str | None:
    return " ".join(text.split()) or None if text else None


def _positive(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def _locations(image: _Image) -> list[_Location]:
    """The image's locations. An unreadable one becomes an empty location: it has no licence, so the image is unknown."""
    found: list[_Location] = []
    for raw in image.locations:
        try:
            found.append(_Location.model_validate(raw))
        except ValidationError:
            found.append(_Location())
    return found


def location_license(location: _Location, parts: AttributionParts) -> License:
    """Map one location's licence id; the CC version comes from its URL, which must agree with the id."""
    ref = location.license or _Ref()
    code = (ref.id or "").strip().lower()
    statement = _clean(ref.label) or (code or None)
    if code == "pdm":
        return licenses.build_license(
            license_id=licenses.PD_MARK, basis=RightsBasis.PD_MARK, confidence=Confidence.EXPLICIT_PER_ITEM, parts=parts, version="1.0"
        )
    if code == "cc-0":
        return licenses.build_license(
            license_id="CC0-1.0", basis=RightsBasis.CC0, confidence=Confidence.EXPLICIT_PER_ITEM, parts=parts, version="1.0"
        )
    mapped = licenses.from_cc_url(ref.url) if code in _CC_IDS and ref.url else None
    if mapped is None or re.match(rf"CC-{re.escape(code.removeprefix('cc-').upper())}-\d", mapped[0]) is None:
        return licenses.unknown_license(parts, source_statement=statement)
    license_id, version = mapped
    return licenses.build_license(
        license_id=license_id,
        basis=RightsBasis.CC_LICENSE,
        confidence=Confidence.EXPLICIT_PER_ITEM,
        parts=parts,
        url=ref.url,
        version=version,
    )


class WellcomeProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="wellcome",
        name=SOURCE_NAME,
        homepage="https://wellcomecollection.org",
        terms_url="https://developers.wellcomecollection.org/",
        license_summary="Per-image licences: Public Domain Mark, CC0, CC BY, CC BY-NC (hidden), in copyright (unknown)",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=100,
        max_offset=RESULT_CAP,
        server_side_filters=frozenset({ServerFilter.LICENSE}),
        max_concurrency=1,
        min_interval_s=0.5,
        timeout_s=None,
        download_host_suffixes=(IIIF_HOST,),
        clip_id_pattern=r"[a-z0-9]{6,16}",
        media_types=frozenset({MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    def _shape_error(self) -> ProviderError:
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    # --- mapping -------------------------------------------------------------------------------------------------

    def _iiif_base(self, locations: list[_Location]) -> str | None:
        """The IIIF Image API base of the first image-service location on the allowlisted host, else ``None``."""
        for location in locations:
            if (location.locationType or _Ref()).id != "iiif-image" or not location.url:
                continue
            url = parse_url(location.url)
            if url is None:
                continue
            match = _IIIF_PATH_RE.match(url.path)
            if match is not None and not url.query and host_allowed(url, self.info.download_host_suffixes):
                return f"https://{IIIF_HOST}/image/{match.group(1)}"
        return None

    @staticmethod
    def _creator(image: _Image, locations: list[_Location]) -> str | None:
        contributors: list[_Contributor] = []
        for raw in image.source.contributors:
            try:
                contributors.append(_Contributor.model_validate(raw))
            except ValidationError:
                continue
        contributors.sort(key=lambda c: c.primary is not True)
        for contributor in contributors:
            label = _clean((contributor.agent or _Ref()).label)
            if label:
                return label
        return next((credit for location in locations if (credit := _clean(location.credit))), None)

    @staticmethod
    def _license(locations: list[_Location], parts: AttributionParts) -> License:
        """Every location must carry the same known licence; no locations, an unknown or conflicting licences → unknown."""
        mapped = [location_license(location, parts) for location in locations]
        if not mapped:
            return licenses.unknown_license(parts)
        if any(lic.id == licenses.UNKNOWN for lic in mapped):
            return next(lic for lic in mapped if lic.id == licenses.UNKNOWN)
        if len({lic.id for lic in mapped}) > 1:
            return licenses.unknown_license(parts, source_statement="conflicting licences on the image's locations")
        return mapped[0]

    @staticmethod
    def _access_problem(locations: list[_Location]) -> str | None:
        for location in locations:
            statuses = [(condition.status or _Ref()).id for condition in location.accessConditions]
            if not statuses or any(status != "open" for status in statuses):
                shown = ", ".join(sorted({s or "unknown" for s in statuses})) or "unknown"
                return f"access not open ({shown})"
        return None

    def _clip(self, image: _Image, size: tuple[int | None, int | None] = (None, None)) -> Clip | None:
        """Map one record; ``None`` when its ids are unsafe (search then returns an ``unusable_clip`` placeholder)."""
        try:
            clip_id = validate_clip_id(self.info, image.id)
        except OpenFootageError:
            return None
        if _WORK_ID_RE.match(image.source.id) is None:
            return None
        page_url = f"{SITE}{image.source.id}/images?id={clip_id}"
        title = _clean(image.source.title) or f"Wellcome image {clip_id}"
        locations = _locations(image)
        creator = self._creator(image, locations)
        base = self._iiif_base(locations)
        unusable = "no IIIF image" if base is None else self._access_problem(locations)
        parts = AttributionParts(title=title, author=creator, source_name=SOURCE_NAME, page_url=page_url)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=MediaType.IMAGE,
            unusable_reason=unusable,
            title=title,
            width=size[0],
            height=size[1],
            thumbnail_url=f"{base}/full/400,/0/default.jpg" if base else None,
            page_url=page_url,
            creator=creator,
            license=self._license(locations, parts),
        )

    # --- search --------------------------------------------------------------------------------------------------

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int) -> ProviderPage:
        if page * page_size > RESULT_CAP:
            return self._deep_paging_page()
        params: dict[str, str | int] = {
            "query": " ".join(request.query.split()),
            "page": page,
            "pageSize": page_size,
            "include": "source.contributors",
        }
        if request.commercial_only:
            params["locations.license"] = COMMERCIAL_LICENSES
        try:
            body = await self._http.get_json(
                self.info.id,
                self._politeness,
                API,
                params=params,
                deadline=request.deadline,
                accept=_is_result_list,
                error_body=True,
            )
        except HttpStatusError as exc:
            description = exc.body.get("description") if isinstance(exc.body, dict) else None
            if exc.status == 400 and isinstance(description, str) and description.startswith(DEEP_PAGING_TEXT):
                return self._deep_paging_page()
            raise
        if not isinstance(body, dict) or not isinstance(raw_items := body.get("results"), list):  # pragma: no cover - accept
            raise self._shape_error()
        clips: list[Clip] = []
        for position, raw in enumerate(raw_items):
            try:
                clip = self._clip(_Image.model_validate(raw))
            except ValidationError:
                clip = None
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        total = body.get("totalResults")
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

    async def _image(self, clip_id: str) -> _Image:
        try:
            body = await self._http.get_json(
                self.info.id,
                self._politeness,
                f"{API}/{quote(clip_id, safe='')}",
                params={"include": "source.contributors"},
                accept=_is_image,
            )
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            raise
        try:
            return _Image.model_validate(body)
        except ValidationError:
            raise self._shape_error() from None

    async def _size(self, base: str) -> tuple[int | None, int | None]:
        body = await self._http.get_json(self.info.id, self._politeness, f"{base}/info.json", accept=_is_info)
        try:
            info = _Info.model_validate(body)
        except ValidationError:
            return None, None
        return _positive(info.width), _positive(info.height)

    @staticmethod
    def _renditions(base: str, width: int | None, height: int | None) -> tuple[Rendition, ...]:
        renditions = [Rendition(id="max", url=f"{base}/full/max/0/default.jpg", container="jpg", width=width, height=height)]
        for w in IIIF_WIDTHS:
            if width is not None and w < width:
                h = round(w * height / width) if height else None
                renditions.append(Rendition(id=f"w{w}", url=f"{base}/full/{w},/0/default.jpg", container="jpg", width=w, height=h))
        return tuple(renditions)

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        image = await self._image(clip_id)
        base = self._iiif_base(_locations(image))
        size = await self._size(base) if base else (None, None)
        clip = self._clip(image, size)
        if clip is None or clip.clip_id != clip_id:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        renditions = self._renditions(base, *size) if base and clip.unusable_reason is None else ()
        return ClipDetails(clip=clip, renditions=renditions)

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=MediaType.IMAGE)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = WellcomeProvider
