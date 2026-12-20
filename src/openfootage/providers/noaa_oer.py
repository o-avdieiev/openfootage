"""NOAA Ocean Exploration video provider (NOAA OneStop granule search, ``data.noaa.gov/onestop``).

Search is POST-only (a JSON body; GET answers HTTP 400). Each granule is one ROV video segment or highlight clip. The
only direct download is a 360p H.264 MP4; the 1080i ProRes master is an order page on the NCEI video portal and is
not offered. NOAA Ocean Exploration states that all video on its portal is public domain, so the licence is a source
default (US government work) that restrictive evidence (partner collections, courtesy credits, copyright notices)
always overrides.
"""

import re
from collections.abc import Sequence
from typing import ClassVar, Final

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
    pick_rendition,
    unusable_clip,
    validate_clip_id,
)

API: Final = "https://data.noaa.gov/onestop/api/search"
SEARCH_URL: Final = f"{API}/search/granule"
DETAILS_URL: Final = f"{API}/granule/"
PAGE_URL: Final = "https://data.noaa.gov/onestop/granules/details/"
PROJECT: Final = "NOAAOceanExploration"
SOURCE_NAME: Final = "NOAA Ocean Exploration"
OER_PARENT_PREFIX: Final = "gov.noaa.ncei.oer"
# Verified live: offset + max up to 10,000 answers 200; past it (offset 10,000, or 9,998 + 5) HTTP 500.
DEEP_PAGING_CAP: Final = 10_000
DESCRIPTION_MAX: Final = 500
NO_MP4_REASON: Final = "no direct MP4 download (the ProRes master is only available by order from the NCEI portal)"

_DURATION_RE: Final = re.compile(r"\bfor (\d+) seconds?\b", re.IGNORECASE)
_HEIGHT_RE: Final = re.compile(r"\b(\d{3,4})[PI]\b", re.IGNORECASE)
_COURTESY_RE: Final = re.compile(r"\bcourtesy(?:\s+of)?\s*:?\s*([^\n.;]*)", re.IGNORECASE)
_NOAA_RE: Final = re.compile(
    r"\b(?:NOAA|OER|NCEI|National Oceanic and Atmospheric Administration|Okeanos Explorer|Office of Ocean Exploration"
    r"|National Marine Sanctuar(?:y|ies)|BOEM|Bureau of Ocean Energy Management|USGS|U\.\s?S\. Geological Survey)\b",
    re.IGNORECASE,
)
# Agency names that contain a separator word, protected before a credit is split into parties.
_NOAA_PHRASE_RE: Final = re.compile(r"\bOcean Exploration and Research\b", re.IGNORECASE)
_PARTY_SPLIT_RE: Final = re.compile(r"\s*(?:/|,|;|&|\+|\band\b|\bwith\b|\bplus\b|\bvia\b)\s*", re.IGNORECASE)
_YEAR_RE: Final = re.compile(r"\b(?:19|20)\d{2}\b")
_LUCENE_SPECIAL_RE: Final = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')


class _Link(BaseModel):
    model_config = ConfigDict(extra="ignore")

    linkUrl: str  # upstream field name
    linkProtocol: str | None = None  # upstream field name


class _Attributes(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str | None = None
    description: str | None = None
    fileIdentifier: str | None = None  # upstream field name
    parentIdentifier: str | None = None  # upstream field name
    thumbnail: str | None = None
    beginDate: str | None = None  # upstream field name
    links: list[_Link] = []
    dataFormats: list[dict[str, JsonValue]] = []  # upstream field name
    gcmdProjects: list[str] = []  # upstream field name


class _Granule(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    attributes: _Attributes


def _has_data(body: JsonValue) -> bool:
    return isinstance(body, dict) and isinstance(body.get("data"), list)


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(value.split())
    return text or None


def escape_query(query: str) -> str:
    """Escape Lucene query syntax: OneStop parses ``queryText`` as a query string (``*`` alone is a 400)."""
    return _LUCENE_SPECIAL_RE.sub(r"\\\1", query)


def duration_from_title(title: str | None) -> float | None:
    """Granule titles end in ``... for <n> seconds``; that is the only duration OneStop carries."""
    match = _DURATION_RE.search(title or "")
    return float(match.group(1)) if match else None


def mp4_height(formats: Sequence[str]) -> int | None:
    """Frame height of the MP4 rendition from a ``dataFormats`` name such as ``MP4 WRAPPED/.MP4, CODEC=H.264, 360P``."""
    for name in formats:
        if ".MP4" in name.upper():
            match = _HEIGHT_RE.search(name)
            if match:
                return int(match.group(1))
    return None


def _is_partner_credit(credit: str) -> bool:
    """A credit naming any party that is not NOAA (or a federal ocean agency). Every party must be federal: a shared
    credit such as ``NOAA Ocean Exploration and Ocean Exploration Trust`` is partner footage. Only an expedition label
    after the first party (``NOAA Ocean Exploration, Gulf of Mexico 2014``, recognised by its year) is not a party."""
    parties = [p for p in _PARTY_SPLIT_RE.split(_NOAA_PHRASE_RE.sub("OER", credit)) if p.strip(" .")]
    if not parties:
        return False
    return any(not _NOAA_RE.search(p) and (i == 0 or not _YEAR_RE.search(p)) for i, p in enumerate(parties))


def _partner_credits(text: str | None) -> list[str]:
    """``courtesy (of) ...`` credits that name a party other than NOAA: another party supplied the footage."""
    credits = (_clean(match) for match in _COURTESY_RE.findall(text or ""))
    return [credit for credit in credits if credit and _is_partner_credit(credit)]


class NoaaOerProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="noaa_oer",
        name="NOAA Ocean Exploration video",
        homepage="https://www.ncei.noaa.gov/access/ocean-exploration/video/",
        terms_url="https://oceanexplorer.noaa.gov/about/media-kit/",
        license_summary="Public domain (US government work) per NOAA Ocean Exploration; credit NOAA Ocean Exploration; 360p MP4 only",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.OFFSET,
        max_page_size=100,
        max_offset=DEEP_PAGING_CAP,
        max_concurrency=1,
        min_interval_s=0.5,
        timeout_s=None,
        download_host_suffixes=("ncei.noaa.gov", "nodc.noaa.gov"),
        clip_id_pattern=r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        media_types=frozenset({MediaType.VIDEO}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    # --- mapping -------------------------------------------------------------------------------------------------

    def _license(self, attrs: _Attributes, title: str, page_url: str) -> License:
        caveats = {Caveat.NO_ENDORSEMENT}
        partners = _partner_credits(attrs.description)
        if partners or not (attrs.parentIdentifier or "").startswith(OER_PARENT_PREFIX):
            # A partner collection or a courtesy credit: footage supplied by another party, not a NOAA work.
            caveats.add(Caveat.THIRD_PARTY_CONTENT)
        author = partners[0] if partners else SOURCE_NAME
        parts = AttributionParts(title=title, author=author, source_name=SOURCE_NAME, page_url=page_url)
        if licenses.has_copyright_notice(attrs.title) or licenses.has_copyright_notice(attrs.description):
            # NOAA's media kit: items whose caption says "copyright" need additional permissions.
            return licenses.unknown_license(parts, caveats=caveats)
        return licenses.build_license(
            license_id=licenses.US_GOV_PD,
            basis=RightsBasis.US_GOV_WORK,
            confidence=Confidence.SOURCE_DEFAULT,
            parts=parts,
            caveats=caveats,
            jurisdiction_note=licenses.US_GOV_NOTE,
        )

    def _mp4_url(self, attrs: _Attributes) -> str | None:
        for link in attrs.links:
            url = link.linkUrl.strip()
            if (link.linkProtocol or "").upper() != "HTTP" or not httpx.URL(url).path.lower().endswith(".mp4"):
                continue
            if host_allowed(httpx.URL(url), self.info.download_host_suffixes):
                return url
        return None

    @staticmethod
    def _height(attrs: _Attributes) -> int | None:
        return mp4_height([name for f in attrs.dataFormats if isinstance(name := f.get("name"), str)])

    def _clip(self, granule: _Granule) -> Clip | None:
        """Map one granule; ``None`` when its id is unsafe (search then returns an ``unusable_clip`` placeholder)."""
        try:
            clip_id = validate_clip_id(self.info, granule.id.lower())
        except OpenFootageError:
            return None
        attrs = granule.attributes
        title = _clean(attrs.title) or _clean(attrs.fileIdentifier) or clip_id
        page_url = PAGE_URL + clip_id
        has_mp4 = self._mp4_url(attrs) is not None
        thumbnail = (attrs.thumbnail or "").strip()
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            unusable_reason=None if has_mp4 else NO_MP4_REASON,
            title=title,
            description=licenses.strip_html(attrs.description or "", max_len=DESCRIPTION_MAX) or None,
            duration_s=duration_from_title(attrs.title),
            height=self._height(attrs) if has_mp4 else None,
            thumbnail_url=thumbnail if thumbnail.startswith("https://") else None,
            page_url=page_url,
            creator=SOURCE_NAME,
            date=attrs.beginDate[:10] if attrs.beginDate else None,
            license=self._license(attrs, title, page_url),
        )

    @staticmethod
    def _parse(raw: JsonValue) -> _Granule | None:
        try:
            return _Granule.model_validate(raw)
        except ValidationError:
            return None

    def _data(self, body: JsonValue) -> list[JsonValue]:
        data = body.get("data") if isinstance(body, dict) else None
        if not isinstance(data, list):  # pragma: no cover - ``accept`` already rejects such bodies
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        return data

    # --- search --------------------------------------------------------------------------------------------------

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    async def search(self, request: ProviderSearch) -> ProviderPage:
        if request.offset >= DEEP_PAGING_CAP:
            return self._deep_paging_page()
        size = min(request.size, self.info.max_page_size, DEEP_PAGING_CAP - request.offset)
        body: JsonValue = {
            "queries": [{"type": "queryText", "value": escape_query(request.query)}],
            "filters": [{"type": "facet", "name": "projects", "values": [PROJECT]}],
            "facets": False,
            "page": {"max": size, "offset": request.offset},
            "summary": False,
        }
        response = await self._http.post_json(
            self.info.id, self._politeness, SEARCH_URL, json_body=body, deadline=request.deadline, accept=_has_data
        )
        raw_items = self._data(response)
        clips: list[Clip] = []
        for position, raw in enumerate(raw_items):
            granule = self._parse(raw)
            clip = self._clip(granule) if granule is not None else None
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        meta = response.get("meta") if isinstance(response, dict) else None
        total = meta.get("total") if isinstance(meta, dict) else None
        total = total if isinstance(total, int) and not isinstance(total, bool) else None
        exhausted = len(raw_items) < size or (total is not None and request.offset + len(raw_items) >= total)
        return ProviderPage(clips=tuple(clips), native_count=len(raw_items), exhausted=exhausted, total=total)

    # --- details -------------------------------------------------------------------------------------------------

    async def _granule(self, clip_id: str) -> _Granule:
        try:
            body = await self._http.get_json(self.info.id, self._politeness, DETAILS_URL + clip_id, accept=_has_data)
        except HttpStatusError as exc:
            # An unknown id answers HTTP 500 upstream, which an outage also does; only a 404 means "not found".
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            raise
        for raw in self._data(body):
            granule = self._parse(raw)
            if (
                granule is not None
                and granule.id.lower() == clip_id
                and PROJECT.lower() in (p.lower() for p in granule.attributes.gcmdProjects)
            ):
                return granule
        raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id.lower())
        granule = await self._granule(clip_id)
        clip = self._clip(granule)
        if clip is None:  # pragma: no cover - the granule's id equals the already validated clip id
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        url = self._mp4_url(granule.attributes)
        renditions = () if url is None else (Rendition(id="360p", url=url, container="mp4", height=self._height(granule.attributes)),)
        return ClipDetails(clip=clip, renditions=renditions)

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = NoaaOerProvider
