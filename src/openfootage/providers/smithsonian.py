"""Smithsonian Open Access images (``api.si.edu``), keyed with an api.data.gov key.

Only CC0 items are usable: the search asks for ``media_usage:CC0`` upstream, and a clip's licence is CC0 only when both
the record's ``metadata_usage.access`` and the chosen image's ``usage.access`` say ``CC0`` and no rights note or credit
line carries a copyright notice. Everything else is unknown. One clip per record: its first CC0 image (or, failing
that, its first image) with that image's resources as renditions.
"""

import re
from typing import ClassVar, Final

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError, SourceWarning
from openfootage.http import HttpClient, HttpStatusError, host_allowed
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
    pick_rendition,
    unusable_clip,
    validate_clip_id,
)

API: Final = "https://api.si.edu/openaccess/api/v1.0"
SEARCH_URL: Final = f"{API}/search"
CONTENT_URL: Final = f"{API}/content/"
SITE: Final = "https://www.si.edu/openaccess"
COLLECTIONS_DETAIL: Final = "https://collections.si.edu/search/detail/"
SOURCE_NAME: Final = "Smithsonian Open Access"
KEY_ENV: Final = "OPENFOOTAGE_SMITHSONIAN_API_KEY"
IMAGE_HOST: Final = "ids.si.edu"
# Assumed Solr window (not documented); past it the provider stops and reports deep_paging_limit.
PAGING_CAP: Final = 10_000
QUERY_SUFFIX: Final = "AND online_media_type:Images AND media_usage:CC0"
# Solr syntax in the caller's text would change the query (or break it); such characters become spaces.
_SOLR_SPECIAL_RE: Final = re.compile(r'[+\-&|!(){}\[\]^"~*?:\\/]')
_RENDITION_LABELS: Final = {
    "high-resolution jpeg": ("jpg", "jpg"),
    "high-resolution tiff": ("tif", "tif"),
    "screen image": ("screen", "jpg"),
}


class _Labelled(BaseModel):
    model_config = ConfigDict(extra="ignore")

    label: str | None = None
    content: str | None = None


class _Usage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    access: str | None = None


class _Resource(BaseModel):
    model_config = ConfigDict(extra="ignore")

    label: str | None = None
    url: str | None = None
    width: int | None = None
    height: int | None = None


class _Media(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: str | None = None
    idsId: str | None = None
    usage: _Usage | None = None
    width: int | None = None
    height: int | None = None
    thumbnail: str | None = None
    resources: list[JsonValue] = []


class _OnlineMedia(BaseModel):
    model_config = ConfigDict(extra="ignore")

    media: list[JsonValue] = []


class _Descriptive(BaseModel):
    model_config = ConfigDict(extra="ignore")

    record_link: str | None = None
    data_source: str | None = None
    metadata_usage: _Usage | None = None
    online_media: _OnlineMedia | None = None


class _Freetext(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: list[_Labelled] = []
    date: list[_Labelled] = []
    notes: list[_Labelled] = []
    creditLine: list[_Labelled] = []
    objectRights: list[_Labelled] = []
    dataSource: list[_Labelled] = []


class _Content(BaseModel):
    model_config = ConfigDict(extra="ignore")

    descriptiveNonRepeating: _Descriptive = _Descriptive()
    freetext: _Freetext = _Freetext()


class _Row(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    title: str | None = None
    url: str | None = None
    unitCode: str | None = None
    content: _Content = _Content()


def _accept_search(body: JsonValue) -> bool:
    response = body.get("response") if isinstance(body, dict) else None
    return isinstance(response, dict) and isinstance(response.get("rows"), list)


def _accept_content(body: JsonValue) -> bool:
    response = body.get("response") if isinstance(body, dict) else None
    return isinstance(response, dict) and isinstance(response.get("id"), str)


def _positive_int(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def _clean(text: str | None) -> str | None:
    return " ".join(licenses.strip_html(text).split()) or None if text else None


def _is_cc0(usage: _Usage | None) -> bool:
    return usage is not None and (usage.access or "").strip().upper() == "CC0"


def _ids_url(url: str | None) -> bool:
    return url is not None and url.startswith("https://") and host_allowed(httpx.URL(url), (IMAGE_HOST,))


def search_query(query: str) -> str:
    """The Solr query: the caller's words (Solr syntax neutralised) restricted to CC0 images."""
    words = " ".join(_SOLR_SPECIAL_RE.sub(" ", query).split())
    return f"({words}) {QUERY_SUFFIX}" if words else f"* {QUERY_SUFFIX}"


def images(row: _Row) -> list[_Media]:
    media = row.content.descriptiveNonRepeating.online_media
    found: list[_Media] = []
    for raw in media.media if media else []:
        try:
            item = _Media.model_validate(raw)
        except ValidationError:
            continue
        if (item.type or "").strip().lower() == "images":
            found.append(item)
    return found


def primary_image(row: _Row) -> _Media | None:
    """The first CC0 image of a record, else its first image (whose licence is then unknown)."""
    found = images(row)
    return next((m for m in found if _is_cc0(m.usage)), found[0] if found else None)


def rights_texts(row: _Row) -> list[str]:
    freetext = row.content.freetext
    return [entry.content for entry in (*freetext.objectRights, *freetext.notes, *freetext.creditLine) if entry.content]


def is_cc0_record(row: _Row, image: _Media) -> bool:
    """CC0 only when the record and the image both say CC0, every rights statement says CC0 and nothing claims copyright."""
    if not (_is_cc0(row.content.descriptiveNonRepeating.metadata_usage) and _is_cc0(image.usage)):
        return False
    if any("cc0" not in (entry.content or "").lower() for entry in row.content.freetext.objectRights):
        return False
    return not any(licenses.has_copyright_notice(text) for text in rights_texts(row))


class SmithsonianProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="smithsonian",
        name="Smithsonian Open Access",
        homepage=SITE,
        terms_url="https://www.si.edu/termsofuse",
        license_summary="CC0 images only (record and image both CC0); everything else unknown",
        protocol_version=PROTOCOL_VERSION,
        requires_key=KEY_ENV,
        default_enabled=True,
        paging=Paging.OFFSET,
        max_page_size=100,
        max_offset=PAGING_CAP,
        server_side_filters=frozenset({ServerFilter.LICENSE}),
        max_concurrency=1,
        min_interval_s=0.5,
        timeout_s=None,
        download_host_suffixes=(IMAGE_HOST,),
        clip_id_pattern=r"[a-z][a-z0-9]{1,15}(?:-[0-9A-Za-z]{1,32}){1,6}",
        media_types=frozenset({MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)
        self._key = settings.api_key(KEY_ENV)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(key={'set' if self._key else 'unset'})"

    # --- requests ------------------------------------------------------------------------------------------------

    def _api_key(self) -> str:
        if self._key is None:
            raise ProviderError(ErrorCode.MISSING_API_KEY, source=self.info.id, env_var=KEY_ENV)
        return self._key

    def _status_error(self, exc: HttpStatusError, clip_id: str | None = None) -> ProviderError:
        if exc.status in (401, 403):
            # api.data.gov answers a bad or missing key with 403 API_KEY_INVALID / API_KEY_MISSING.
            return ProviderError(ErrorCode.API_KEY_REJECTED, source=self.info.id, env_var=KEY_ENV)
        if exc.status == 404 and clip_id is not None:
            return ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return exc

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    # --- mapping -------------------------------------------------------------------------------------------------

    def _page_url(self, row: _Row) -> str:
        link = row.content.descriptiveNonRepeating.record_link
        if link is not None and link.startswith("https://"):
            return link
        if row.url and re.fullmatch(r"edanmdm:[A-Za-z0-9_.-]+", row.url):
            return f"{COLLECTIONS_DETAIL}{row.url}"
        return SITE

    def _license(self, row: _Row, image: _Media, title: str, page_url: str) -> License:
        museum = row.content.descriptiveNonRepeating.data_source or next(
            (e.content for e in row.content.freetext.dataSource if e.content), None
        )
        parts = AttributionParts(title=title, author=_clean(museum), source_name=SOURCE_NAME, page_url=page_url)
        credit = next((e.content for e in row.content.freetext.creditLine if e.content), None)
        statement = f"Credit line: {_clean(credit)}" if credit else None
        if not is_cc0_record(row, image):
            freetext = row.content.freetext
            rights = "; ".join(_clean(e.content) or "" for e in (*freetext.objectRights, *freetext.creditLine) if e.content) or None
            note = "Not confirmed CC0 (record and image usage must both be CC0, with no copyright notice)."
            return licenses.unknown_license(parts, source_statement=f"{note} {rights}" if rights else note)
        return licenses.build_license(
            license_id="CC0-1.0",
            basis=RightsBasis.CC0,
            confidence=Confidence.EXPLICIT_PER_ITEM,
            parts=parts,
            version="1.0",
            source_statement=statement,
        )

    def _clip(self, row: _Row, image: _Media) -> Clip | None:
        try:
            clip_id = validate_clip_id(self.info, row.id)
        except OpenFootageError:
            return None
        page_url = self._page_url(row)
        title = _clean(row.title) or f"Smithsonian object {clip_id}"
        creator = next((_clean(e.content) for e in row.content.freetext.name if e.content), None)
        date = next((_clean(e.content) for e in row.content.freetext.date if e.content), None)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=MediaType.IMAGE,
            title=title,
            width=_positive_int(image.width),
            height=_positive_int(image.height),
            thumbnail_url=image.thumbnail if _ids_url(image.thumbnail) else None,
            page_url=page_url,
            creator=creator,
            date=date,
            license=self._license(row, image, title, page_url),
        )

    def _search_clip(self, raw: JsonValue, position: int) -> Clip:
        try:
            row = _Row.model_validate(raw)
        except ValidationError:
            return unusable_clip(self.info, position, "unusable record")
        image = primary_image(row)
        if image is None:
            return unusable_clip(self.info, position, "no image")
        clip = self._clip(row, image)
        return clip if clip is not None else unusable_clip(self.info, position, "unusable record")

    # --- search --------------------------------------------------------------------------------------------------

    async def search(self, request: ProviderSearch) -> ProviderPage:
        key = self._api_key()
        if request.offset >= PAGING_CAP:
            return self._deep_paging_page()
        rows = min(request.size, self.info.max_page_size, PAGING_CAP - request.offset)
        params: dict[str, str | int] = {"q": search_query(request.query), "start": request.offset, "rows": rows, "api_key": key}
        try:
            body = await self._http.get_json(
                self.info.id, self._politeness, SEARCH_URL, params=params, deadline=request.deadline, accept=_accept_search
            )
        except HttpStatusError as exc:
            raise self._status_error(exc) from None
        response = body.get("response") if isinstance(body, dict) else None
        if not isinstance(response, dict) or not isinstance(raw_rows := response.get("rows"), list):  # pragma: no cover - accept
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        clips = tuple(self._search_clip(raw, position) for position, raw in enumerate(raw_rows))
        total = response.get("rowCount")
        total = total if isinstance(total, int) else None
        end = request.offset + len(raw_rows)
        exhausted = len(raw_rows) < rows or (total is not None and end >= total)
        warnings: tuple[SourceWarning, ...] = ()
        if not exhausted and end >= PAGING_CAP:
            exhausted = True
            warnings = (ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning(),)
        return ProviderPage(clips=clips, native_count=len(raw_rows), exhausted=exhausted, total=total, warnings=warnings)

    # --- details -------------------------------------------------------------------------------------------------

    async def _row(self, clip_id: str) -> _Row:
        key = self._api_key()
        try:
            body = await self._http.get_json(
                self.info.id, self._politeness, f"{CONTENT_URL}{clip_id}", params={"api_key": key}, accept=_accept_content
            )
        except HttpStatusError as exc:
            raise self._status_error(exc, clip_id) from None
        try:
            row = _Row.model_validate(body.get("response") if isinstance(body, dict) else None)
        except ValidationError:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape") from None
        if row.id != clip_id:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return row

    @staticmethod
    def _renditions(image: _Media) -> tuple[Rendition, ...]:
        found: dict[str, Rendition] = {}
        for raw in image.resources:
            try:
                resource = _Resource.model_validate(raw)
            except ValidationError:
                continue
            known = _RENDITION_LABELS.get((resource.label or "").strip().lower())
            if known is None or not _ids_url(resource.url) or known[0] in found:
                continue
            rendition_id, container = known
            found[rendition_id] = Rendition(
                id=rendition_id,
                url=resource.url or "",
                container=container,
                width=_positive_int(resource.width),
                height=_positive_int(resource.height),
            )
        return tuple(found.values())

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        row = await self._row(clip_id)
        image = primary_image(row)
        if image is None:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        clip = self._clip(row, image)
        if clip is None:  # pragma: no cover - the id was validated above
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return ClipDetails(clip=clip, renditions=self._renditions(image))

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=MediaType.IMAGE)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = SmithsonianProvider
