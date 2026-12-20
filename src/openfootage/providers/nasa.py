"""NASA Image and Video Library provider (``images-api.nasa.gov``).

Search returns no duration or resolution; details read them from the per-asset ``metadata.json``. Rights are a
source default (US government work) refined by the free-text credits NASA attaches to each record.
"""

import asyncio
import re
from collections.abc import Sequence
from typing import ClassVar, Final
from urllib.parse import quote, urlsplit, urlunsplit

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
    fetch_page_window,
    pick_rendition,
    unusable_clip,
    validate_clip_id,
)

API: Final = "https://images-api.nasa.gov"
PAGE_URL: Final = "https://images.nasa.gov/details/"
SOURCE_NAME: Final = "NASA"
DEEP_PAGING_CAP: Final = 10_000  # verified live: page * page_size up to 10,000 answers 200, beyond it HTTP 400

NASA_POLICY_NOTE: Final = (
    "Made at JPL, which Caltech operates for NASA; NASA's media guidelines generally allow reuse, "
    "but the work may not be a US government work."
)
THIRD_PARTY_NOTE: Final = (
    "Credited to an organisation other than NASA, or carries a copyright notice; that party may hold rights, "
    "and the work may not be a US government work."
)

_BASE_CAVEATS: Final = frozenset({Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT, Caveat.PUBLICITY_LIKENESS})
_DOWNGRADE_CAVEATS: Final = frozenset({Caveat.THIRD_PARTY_CONTENT, Caveat.CONTRACTOR_MADE})
_CREDIT_RE: Final = re.compile(r"\bcredits?\s*:\s*([^\n]*)", re.IGNORECASE)
_COURTESY_RE: Final = re.compile(r"\bcourtesy(?:\s+of)?\s*:?\s*([^\n]*?)(?:\.(?:\s|$)|\n|$)", re.IGNORECASE)
DESCRIPTION_MAX: Final = 500
_RENDITION_RE: Final = re.compile(r"~(orig|large|medium|small|mobile|preview)\.(mp4|mov)$", re.IGNORECASE)
_RENDITION_ORDER: Final = ("orig", "large", "medium", "small", "mobile", "preview")
_SMALLEST_ORDER: Final = ("mobile", "preview", "small")
_EMPTY_CREDITS: Final = frozenset({"", "n/a", "na", "none", "unknown"})
_SIZE_UNITS: Final = {"b": 1, "bytes": 1, "kb": 1000, "kib": 1024, "mb": 1000**2, "mib": 1024**2, "gb": 1000**3, "gib": 1024**3}


class _NasaData(BaseModel):
    model_config = ConfigDict(extra="ignore")

    nasa_id: str
    title: str | None = None
    description: str | None = None
    center: str | None = None
    date_created: str | None = None
    media_type: str | None = None
    photographer: str | None = None
    secondary_creator: str | None = None


class _NasaLink(BaseModel):
    model_config = ConfigDict(extra="ignore")

    href: str
    rel: str | None = None


class _NasaItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    data: list[_NasaData]
    links: list[_NasaLink] = []


def _has_collection(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("collection"), dict)


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(value.split())
    return None if text.lower() in _EMPTY_CREDITS else text


def credit_line(description: str | None) -> str | None:
    """The last ``Credit:`` / ``Image credit:`` / ``Video credit:`` segment of a description, if any."""
    if not description:
        return None
    matches = _CREDIT_RE.findall(description)
    if not matches:
        return None
    return _clean(matches[-1].strip().rstrip("."))


def courtesy_lines(description: str | None) -> list[str]:
    """Every ``courtesy of ...`` segment of a description (credits that do not use a ``Credit:`` label)."""
    if not description:
        return []
    return [text for match in _COURTESY_RE.findall(description) if (text := _clean(match.strip()))]


def parse_duration(value: JsonValue) -> float | None:
    """``H:MM:SS`` / ``M:SS`` (exiftool's long form) or ``12.5 s`` (its short form) to seconds."""
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*s", text)
    if match:
        return float(match.group(1))
    parts = text.split(":")
    if not 2 <= len(parts) <= 3 or not all(re.fullmatch(r"\d+(?:\.\d+)?", p) for p in parts):
        return None
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + float(part)
    return seconds


def parse_size(value: JsonValue) -> int | None:
    """``54 MB`` / ``1632 MiB`` / ``950 kB`` to bytes; ``None`` when unparseable."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([A-Za-z]+)", value.strip())
    if match is None:
        return None
    factor = _SIZE_UNITS.get(match.group(2).lower())
    return None if factor is None else int(float(match.group(1)) * factor)


def _positive_int(value: JsonValue) -> int | None:
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _https(url: str) -> str:
    """Upgrade ``http://`` to ``https://`` and percent-encode the path (asset hrefs carry raw spaces)."""
    parts = urlsplit(url.strip())
    scheme = "https" if parts.scheme == "http" else parts.scheme
    return urlunsplit((scheme, parts.netloc, quote(parts.path, safe="/~%:@!$&'()*+,;="), parts.query, ""))


class _Metadata:
    """The fields of an asset's ``metadata.json`` that the provider uses; any of them may be missing."""

    def __init__(self, body: JsonValue = None) -> None:
        fields = body if isinstance(body, dict) else {}
        self.duration_s = parse_duration(fields.get("QuickTime:Duration"))
        self.width = _positive_int(fields.get("QuickTime:ImageWidth"))
        self.height = _positive_int(fields.get("QuickTime:ImageHeight"))
        self.bytes = parse_size(fields.get("File:FileSize"))
        rights = fields.get("XMP:Rights")
        self.rights = " ".join(rights.split()) if isinstance(rights, str) and rights.strip() else None


class NasaProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="nasa",
        name="NASA Image and Video Library",
        homepage="https://images.nasa.gov",
        terms_url="https://www.nasa.gov/nasa-brand-center/images-and-media/",
        license_summary="US government works, public domain in the US; NASA insignia, endorsement and likeness restrictions apply",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=100,
        max_offset=DEEP_PAGING_CAP,
        max_concurrency=2,
        min_interval_s=0.0,
        timeout_s=None,
        download_host_suffixes=("images-assets.nasa.gov",),
        clip_id_pattern=r"[^/\\?#%\x00-\x1f]{1,200}",
        media_types=frozenset({MediaType.VIDEO}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    # --- mapping -------------------------------------------------------------------------------------------------

    def _page_url(self, nasa_id: str) -> str:
        return PAGE_URL + quote(nasa_id, safe="")

    def _license(self, data: _NasaData, title: str, page_url: str, rights: str | None) -> License:
        credit = credit_line(data.description)
        credits = (credit, *courtesy_lines(data.description), _clean(data.secondary_creator), _clean(data.photographer))
        caveats = set(_BASE_CAVEATS) | licenses.credit_caveats(credits)
        if licenses.has_copyright_notice(rights) or licenses.has_copyright_notice(data.description):
            caveats.add(Caveat.THIRD_PARTY_CONTENT)
        if (data.center or "").strip().upper() == "JPL":
            caveats.add(Caveat.CONTRACTOR_MADE)
        license_id, basis, note = licenses.US_GOV_PD, RightsBasis.US_GOV_WORK, licenses.US_GOV_NOTE
        author = credit
        if caveats & _DOWNGRADE_CAVEATS:
            # JPL, contractor or partner material: NASA's media guidelines (credit required), never a US government work.
            license_id, basis = licenses.NASA_MEDIA_GUIDELINES, RightsBasis.AGENCY_POLICY
            note = NASA_POLICY_NOTE if Caveat.CONTRACTOR_MADE in caveats else THIRD_PARTY_NOTE
            # Credit the party that triggered the downgrade when there is no explicit credit line.
            author = author or next((c for c in credits[1:] if c and licenses.credit_caveats([c])), None)
        parts = AttributionParts(title=title, author=author or SOURCE_NAME, source_name=SOURCE_NAME, page_url=page_url)
        return licenses.build_license(
            license_id=license_id,
            basis=basis,
            confidence=Confidence.SOURCE_DEFAULT,
            parts=parts,
            caveats=caveats,
            jurisdiction_note=note,
            source_statement=rights,
        )

    def _clip(self, item: _NasaItem, metadata: _Metadata | None = None) -> Clip | None:
        """Map one record; ``None`` when its id is unsafe (search then returns an ``unusable_clip`` placeholder)."""
        data = item.data[0]
        try:
            clip_id = validate_clip_id(self.info, data.nasa_id)
        except OpenFootageError:
            return None
        meta = metadata or _Metadata()
        title = _clean(data.title) or clip_id
        media_type = (data.media_type or "video").lower()
        page_url = self._page_url(clip_id)
        thumbnail = next((_https(link.href) for link in item.links if link.rel == "preview"), None)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            unusable_reason=None if media_type == "video" else f"not a video ({media_type})",
            title=title,
            description=licenses.strip_html(data.description or "", max_len=DESCRIPTION_MAX) or None,
            duration_s=meta.duration_s,
            width=meta.width,
            height=meta.height,
            thumbnail_url=thumbnail if thumbnail is not None and thumbnail.startswith("https://") else None,
            page_url=page_url,
            creator=_clean(data.secondary_creator) or _clean(data.photographer) or SOURCE_NAME,
            date=data.date_created[:10] if data.date_created else None,
            license=self._license(data, title, page_url, meta.rights),
        )

    def _collection(self, body: JsonValue) -> tuple[dict[str, JsonValue], list[JsonValue]]:
        collection = body.get("collection") if isinstance(body, dict) else None
        items = collection.get("items") if isinstance(collection, dict) else None
        if not isinstance(collection, dict) or not isinstance(items, list):
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        return collection, items

    @staticmethod
    def _parse(raw: JsonValue) -> _NasaItem | None:
        try:
            item = _NasaItem.model_validate(raw)
        except ValidationError:
            return None
        return item if item.data else None

    # --- search --------------------------------------------------------------------------------------------------

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int) -> ProviderPage:
        if page * page_size > DEEP_PAGING_CAP:
            return self._deep_paging_page()
        params: dict[str, str | int] = {"q": request.query, "media_type": "video", "page": page, "page_size": page_size}
        try:
            body = await self._http.get_json(
                self.info.id,
                self._politeness,
                f"{API}/search",
                params=params,
                deadline=request.deadline,
                accept=_has_collection,
                error_body=True,
            )
        except HttpStatusError as exc:
            # Past its result cap NASA answers HTTP 400 {"reason": ...}; on page 1 a 400 is a real error.
            if exc.status == 400 and page > 1 and isinstance(exc.body, dict) and "reason" in exc.body:
                return self._deep_paging_page()
            raise
        collection, raw_items = self._collection(body)
        clips: list[Clip] = []
        for position, raw in enumerate(raw_items):
            item = self._parse(raw)
            clip = self._clip(item) if item is not None else None
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        metadata = collection.get("metadata")
        total = metadata.get("total_hits") if isinstance(metadata, dict) else None
        links = collection.get("links")
        has_next = isinstance(links, list) and any(isinstance(link, dict) and link.get("rel") == "next" for link in links)
        return ProviderPage(
            clips=tuple(clips),
            native_count=len(raw_items),
            exhausted=not has_next or len(raw_items) < page_size,
            total=total if isinstance(total, int) else None,
        )

    async def search(self, request: ProviderSearch) -> ProviderPage:
        async def fetch(page: int, page_size: int) -> ProviderPage:
            return await self._fetch_page(request, page, page_size)

        return await fetch_page_window(request.offset, min(request.size, self.info.max_page_size), fetch)

    # --- details -------------------------------------------------------------------------------------------------

    async def _record(self, clip_id: str) -> _NasaItem:
        params: dict[str, str | int] = {"nasa_id": clip_id, "media_type": "video"}
        body = await self._http.get_json(self.info.id, self._politeness, f"{API}/search", params=params, accept=_has_collection)
        # nasa_id matching upstream is not exact (a prefix matches too), so keep only the record with this very id.
        for raw in self._collection(body)[1]:
            item = self._parse(raw)
            if item is not None and item.data[0].nasa_id == clip_id:
                return item
        raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)

    async def _asset_hrefs(self, clip_id: str) -> list[str]:
        url = f"{API}/asset/{quote(clip_id, safe='')}"
        try:
            body = await self._http.get_json(self.info.id, self._politeness, url, accept=_has_collection)
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            raise
        hrefs: list[str] = []
        for raw in self._collection(body)[1]:
            href = raw.get("href") if isinstance(raw, dict) else None
            if isinstance(href, str):
                hrefs.append(href)
        return hrefs

    async def _metadata(self, clip_id: str) -> _Metadata:
        """Duration, frame size, file size and rights statement; any failure yields unknowns."""
        try:
            pointer = await self._http.get_json(self.info.id, self._politeness, f"{API}/metadata/{quote(clip_id, safe='')}")
            location = pointer.get("location") if isinstance(pointer, dict) else None
            if not isinstance(location, str):
                return _Metadata()
            url = _https(location)
            if not host_allowed(httpx.URL(url), self.info.download_host_suffixes):
                return _Metadata()
            return _Metadata(await self._http.get_json(self.info.id, self._politeness, url))
        except OpenFootageError:
            return _Metadata()

    def _renditions(self, hrefs: Sequence[str], metadata: _Metadata) -> tuple[Rendition, ...]:
        found: dict[str, Rendition] = {}
        for href in hrefs:
            url = _https(href)
            match = _RENDITION_RE.search(url)
            if match is None or not host_allowed(httpx.URL(url), self.info.download_host_suffixes):
                continue
            rendition_id, container = match.group(1).lower(), match.group(2).lower()
            if rendition_id in found:
                continue  # the asset list repeats ~orig.mp4
            if rendition_id == "orig":
                found[rendition_id] = Rendition(
                    id=rendition_id, url=url, container=container, width=metadata.width, height=metadata.height, bytes=metadata.bytes
                )
            else:
                found[rendition_id] = Rendition(id=rendition_id, url=url, container=container)
        return tuple(found[r] for r in _RENDITION_ORDER if r in found)

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        record, hrefs, metadata = await asyncio.gather(self._record(clip_id), self._asset_hrefs(clip_id), self._metadata(clip_id))
        clip = self._clip(record, metadata)
        if clip is None:  # pragma: no cover - the record's id equals the already validated clip id
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return ClipDetails(clip=clip, renditions=self._renditions(hrefs, metadata))

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        by_id = {r.id: r for r in details.renditions}
        chosen: Rendition | None = None
        if rendition == "best":
            chosen = by_id.get("orig")
        elif rendition == "smallest":
            chosen = next((by_id[r] for r in _SMALLEST_ORDER if r in by_id), None)
        if chosen is None:
            chosen = pick_rendition(details.renditions, rendition, source=self.info.id)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = NasaProvider
