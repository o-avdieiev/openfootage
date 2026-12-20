"""US National Archives Catalog provider (``catalog.archives.gov/api/v2``, API key in the ``x-api-key`` header).

Search and details both use ``/records/search``; a record carries its digital objects and its ``useRestriction``, so
details need one request and no second endpoint. NARA's terms forbid storing API content, so nothing is cached.
NARA does not confirm copyright status: only an explicit ``Unrestricted`` use status with no restriction or
copyright evidence maps to "no known restrictions", at ``inferred`` confidence; everything else is unknown.
"""

import re
from typing import ClassVar, Final
from urllib.parse import urlsplit, urlunsplit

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

API: Final = "https://catalog.archives.gov/api/v2"
SEARCH_URL: Final = f"{API}/records/search"
PAGE_URL: Final = "https://catalog.archives.gov/id/"
ENV_VAR: Final = "OPENFOOTAGE_NARA_API_KEY"
SOURCE_NAME: Final = "National Archives"
DEEP_PAGING_CAP: Final = 10_000  # documented: page/limit paging stops at 10,000 results (searchAfter is not used)
DESCRIPTION_MAX: Final = 500
NO_CACHE: Final = 0.0  # NARA's API terms: do not cache or store API content

UNRESTRICTED_NOTE: Final = (
    "NARA marks this record's use status 'Unrestricted'; NARA does not confirm copyright or public-domain status, "
    "and newsreels and donated films may still contain licensed music or third-party material."
)
NOT_JSON_DETAIL: Final = (
    "the catalog answered with its web page instead of JSON; NARA does this when the API key in "
    f"{ENV_VAR} is missing, wrong or over its monthly quota"
)

_VIDEO_EXTENSIONS: Final = frozenset({"mp4", "mov", "m4v"})
_UNRESTRICTED_CAVEATS: Final = frozenset({Caveat.NO_ENDORSEMENT, Caveat.MUSIC_RIGHTS})
_QUOTA_RE: Final = re.compile(r"\b(?:limit|quota|exceeded)\b", re.IGNORECASE)


class _UseRestriction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    status: str | None = None
    note: str | None = None
    specificUseRestrictions: list[JsonValue] = []


class _DigitalObject(BaseModel):
    model_config = ConfigDict(extra="ignore")

    objectUrl: str | None = None
    objectFilename: str | None = None
    objectFileSize: int | None = None
    objectType: str | None = None
    thumbnailUrl: str | None = None


class _Creator(BaseModel):
    model_config = ConfigDict(extra="ignore")

    heading: str | None = None
    creatorType: str | None = None


class _Date(BaseModel):
    model_config = ConfigDict(extra="ignore")

    year: int | None = None
    month: int | None = None
    day: int | None = None


class _Record(BaseModel):
    model_config = ConfigDict(extra="ignore")

    naId: int
    title: str | None = None
    scopeAndContentNote: str | None = None
    creators: list[_Creator] = []
    productionDates: list[_Date] = []
    digitalObjects: list[_DigitalObject] = []
    useRestriction: _UseRestriction | None = None


def _hits(body: JsonValue) -> list[JsonValue] | None:
    outer = body.get("body") if isinstance(body, dict) else None
    hits = outer.get("hits") if isinstance(outer, dict) else None
    inner = hits.get("hits") if isinstance(hits, dict) else None
    return inner if isinstance(inner, list) else None


def _has_hits(body: JsonValue) -> bool:
    return _hits(body) is not None


def _total(body: JsonValue) -> int | None:
    outer = body.get("body") if isinstance(body, dict) else None
    hits = outer.get("hits") if isinstance(outer, dict) else None
    total = hits.get("total") if isinstance(hits, dict) else None
    value = total.get("value") if isinstance(total, dict) else total
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _record_of(raw: JsonValue) -> _Record | None:
    source = raw.get("_source") if isinstance(raw, dict) else None
    record = source.get("record") if isinstance(source, dict) else None
    if record is None:
        return None
    try:
        return _Record.model_validate(record)
    except ValidationError:
        return None


def _clean(value: str | None) -> str | None:
    text = " ".join((value or "").split())
    return text or None


def _https(url: str) -> str:
    parts = urlsplit(url.strip())
    scheme = "https" if parts.scheme == "http" else parts.scheme
    return urlunsplit((scheme, parts.netloc, parts.path, parts.query, ""))


def _extension(obj: _DigitalObject) -> str | None:
    for name in (obj.objectFilename, urlsplit(obj.objectUrl or "").path):
        if name and "." in name:
            ext = name.rsplit(".", 1)[1].lower()
            if ext in _VIDEO_EXTENSIONS:
                return ext
    return None


def _date(dates: list[_Date]) -> str | None:
    """Only the precision NARA knows: ``1945``, ``1945-06`` or ``1945-06-12`` (``logicalDate`` pads unknowns)."""
    for date in dates:
        if date.year is None:
            continue
        if date.month is None:
            return f"{date.year:04d}"
        if date.day is None:
            return f"{date.year:04d}-{date.month:02d}"
        return f"{date.year:04d}-{date.month:02d}-{date.day:02d}"
    return None


def _restriction_texts(use: _UseRestriction) -> list[str]:
    texts: list[str] = []
    for entry in use.specificUseRestrictions:
        if isinstance(entry, str):
            texts.append(entry)
        elif isinstance(entry, dict):
            texts.extend(str(v) for v in entry.values() if isinstance(v, str))
        else:
            texts.append(str(entry))
    return texts


def _statement(use: _UseRestriction | None) -> str | None:
    if use is None:
        return None
    parts = [_clean(use.status), _clean(use.note), *(_clean(t) for t in _restriction_texts(use))]
    return " | ".join(p for p in parts if p) or None


class NaraProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="nara",
        name="US National Archives Catalog",
        homepage="https://catalog.archives.gov",
        terms_url="https://www.archives.gov/research/catalog/help/api",
        license_summary=(
            "Per-record NARA use status; only 'Unrestricted' records count as no known restrictions (inferred: NARA does "
            "not confirm copyright). This product uses the National Archives Catalog API but is not endorsed or "
            "certified by the National Archives and Records Administration."
        ),
        protocol_version=PROTOCOL_VERSION,
        requires_key=ENV_VAR,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=100,
        max_offset=DEEP_PAGING_CAP,
        max_concurrency=1,
        min_interval_s=1.0,
        timeout_s=None,
        download_host_suffixes=("nara-media-001.s3.amazonaws.com",),
        clip_id_pattern=r"[1-9][0-9]{0,11}",
        media_types=frozenset({MediaType.VIDEO}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)
        self.__key = settings.api_key(ENV_VAR)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(keyed={self.__key is not None})"

    # --- requests ------------------------------------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        if self.__key is None:
            raise ProviderError(ErrorCode.MISSING_API_KEY, source=self.info.id, env_var=ENV_VAR)
        return {"x-api-key": self.__key, "Accept": "application/json"}

    async def _get(self, params: dict[str, str | int], deadline: float | None = None) -> JsonValue:
        headers = self._headers()
        try:
            return await self._http.get_json(
                self.info.id,
                self._politeness,
                SEARCH_URL,
                params=params,
                deadline=deadline,
                accept=_has_hits,
                error_body=True,
                headers=headers,
                cache_ttl_s=NO_CACHE,
            )
        except HttpStatusError as exc:
            if exc.status in (401, 403):
                message = exc.body.get("message") if isinstance(exc.body, dict) else None
                if exc.status == 403 and isinstance(message, str) and _QUOTA_RE.search(message):
                    raise ProviderError(ErrorCode.RATE_LIMITED, source=self.info.id) from None
                raise ProviderError(ErrorCode.API_KEY_REJECTED, source=self.info.id, env_var=ENV_VAR) from None
            raise
        except ProviderError as exc:
            if exc.code is ErrorCode.UPSTREAM_ERROR and str(exc.context.get("detail", "")).startswith("invalid JSON"):
                raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail=NOT_JSON_DETAIL) from None
            raise

    # --- mapping -------------------------------------------------------------------------------------------------

    def _license(self, record: _Record, title: str, page_url: str) -> License:
        use = record.useRestriction
        parts = AttributionParts(title=title, author=None, source_name=f"{SOURCE_NAME} (NAID {record.naId})", page_url=page_url)
        statement = _statement(use)
        unrestricted = use is not None and (use.status or "").strip().lower() == "unrestricted"
        # Restrictive evidence always wins: any specific restriction (copyright, donor, ...) or any copyright notice.
        evidence = [] if use is None else [use.note, *_restriction_texts(use)]
        restricted = use is None or bool(use.specificUseRestrictions) or any(map(licenses.has_copyright_notice, [*evidence, title]))
        if not unrestricted or restricted:
            return licenses.unknown_license(parts, source_statement=statement)
        return licenses.build_license(
            license_id=licenses.NO_KNOWN_RESTRICTIONS,
            basis=RightsBasis.AGENCY_POLICY,
            confidence=Confidence.INFERRED,
            parts=parts,
            caveats=_UNRESTRICTED_CAVEATS,
            jurisdiction_note=UNRESTRICTED_NOTE,
            source_statement=statement,
        )

    def _renditions(self, record: _Record) -> tuple[Rendition, ...]:
        renditions: list[Rendition] = []
        seen: set[str] = set()
        for obj in record.digitalObjects:
            ext = _extension(obj)
            if ext is None or not obj.objectUrl:
                continue
            url = _https(obj.objectUrl)
            if url in seen or not url.startswith("https://") or not host_allowed(httpx.URL(url), self.info.download_host_suffixes):
                continue
            seen.add(url)
            size = obj.objectFileSize if obj.objectFileSize and obj.objectFileSize > 0 else None
            renditions.append(Rendition(id=f"file-{len(renditions) + 1}", url=url, container=ext, bytes=size))
        return tuple(renditions)

    def _thumbnail(self, record: _Record) -> str | None:
        for obj in record.digitalObjects:
            if _extension(obj) is not None and obj.thumbnailUrl:
                url = _https(obj.thumbnailUrl)
                if host_allowed(httpx.URL(url), self.info.download_host_suffixes):
                    return url
        return None

    def _unusable_reason(self, record: _Record, renditions: tuple[Rendition, ...]) -> str | None:
        if renditions:
            return None
        if any(_extension(obj) is not None for obj in record.digitalObjects):
            return "video file is not on an allowlisted host"
        return "no online video file"

    def _creator(self, record: _Record) -> str:
        recent = [c for c in record.creators if (c.creatorType or "").strip().lower() == "most recent"]
        for creator in (*recent, *record.creators):
            heading = _clean(creator.heading)
            if heading:
                return heading
        return SOURCE_NAME

    def _clip(self, record: _Record) -> Clip | None:
        """Map one record; ``None`` when its id is unsafe (search then returns an ``unusable_clip`` placeholder)."""
        try:
            clip_id = validate_clip_id(self.info, str(record.naId))
        except OpenFootageError:
            return None
        title = _clean(record.title) or f"NAID {clip_id}"
        page_url = PAGE_URL + clip_id
        description = licenses.strip_html(record.scopeAndContentNote or "", max_len=DESCRIPTION_MAX) or None
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            unusable_reason=self._unusable_reason(record, self._renditions(record)),
            title=title,
            description=description,
            thumbnail_url=self._thumbnail(record),
            page_url=page_url,
            creator=self._creator(record),
            date=_date(record.productionDates),
            license=self._license(record, title, page_url),
        )

    def _hit_list(self, body: JsonValue) -> list[JsonValue]:
        hits = _hits(body)
        if hits is None:  # pragma: no cover - ``accept`` already rejected such bodies
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        return hits

    # --- search --------------------------------------------------------------------------------------------------

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int) -> ProviderPage:
        if page * page_size > DEEP_PAGING_CAP:
            warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
            return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))
        params: dict[str, str | int] = {
            "q": request.query,
            "typeOfMaterials": "Moving Images",
            "availableOnline": "true",
            "page": page,
            "limit": page_size,
        }
        body = await self._get(params, request.deadline)
        raw_hits = self._hit_list(body)
        clips: list[Clip] = []
        for position, raw in enumerate(raw_hits):
            record = _record_of(raw)
            clip = self._clip(record) if record is not None else None
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        total = _total(body)
        reached_total = total is not None and page * page_size >= total
        return ProviderPage(
            clips=tuple(clips),
            native_count=len(raw_hits),
            exhausted=len(raw_hits) < page_size or reached_total,
            total=total,
        )

    async def search(self, request: ProviderSearch) -> ProviderPage:
        self._headers()  # fail before any request without a key

        async def fetch(page: int, page_size: int) -> ProviderPage:
            return await self._fetch_page(request, page, page_size)

        return await fetch_page_window(request.offset, min(request.size, self.info.max_page_size), fetch)

    # --- details -------------------------------------------------------------------------------------------------

    async def _record(self, clip_id: str) -> _Record:
        body = await self._get({"naId_is": clip_id})
        for raw in self._hit_list(body):
            record = _record_of(raw)
            if record is not None and str(record.naId) == clip_id:
                return record
        raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        record = await self._record(clip_id)
        clip = self._clip(record)
        if clip is None:  # pragma: no cover - the record's id equals the already validated clip id
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return ClipDetails(clip=clip, renditions=self._renditions(record))

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = NaraProvider
