"""Europeana provider (Search and Record API v2), including the Openbeelden collection.

Search is limited to video records with media whose rights Europeana classes as open (``reusability=open``), but
every record is still mapped from its own ``edm:rights`` URI: only CC0, the Public Domain Mark and CC BY / BY-SA are
commercially usable; NC and ND licences keep their restrictive flags; rightsstatements.org statements (InC, NoC-NC,
NoC-US, CNE, ...) and anything unrecognised are unknown. When a record carries several rights URIs the more
restrictive one wins. Media must be a direct file on an allowlisted host; many records only link YouTube or Vimeo.

The API key travels as the ``wskey`` query parameter, which the HTTP layer redacts from logs, errors and cache keys.
Europeana echoes the key in its responses (``apikey``, ``link`` and the ``utm_campaign`` of ``guid``), so the provider
never reads those fields.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import ClassVar, Final
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, ProviderError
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
    pick_rendition,
    unusable_clip,
    validate_clip_id,
)

API: Final = "https://api.europeana.eu/record/v2"
SEARCH_URL: Final = f"{API}/search.json"
ITEM_PAGE: Final = "https://www.europeana.eu/item"
SOURCE_NAME: Final = "Europeana"
ENV_VAR: Final = "OPENFOOTAGE_EUROPEANA_API_KEY"
# Verified live: start + rows - 1 may not exceed 1,000; beyond it HTTP 400 with code "400-SL".
PAGING_CAP: Final = 1000
DEEP_PAGING_CODE: Final = "400-SL"
NO_DIRECT_FILE: Final = "no direct media file on an allowed host"

_SEARCH_PARAMS: Final[dict[str, str | int]] = {
    "qf": "TYPE:VIDEO",
    "media": "true",
    "reusability": "open",
    "profile": "minimal",
}
_RECORD_ID_RE: Final = re.compile(r"/([0-9A-Za-z_]{1,64})/([0-9A-Za-z_.-]{1,200})")
_VIDEO_EXTENSIONS: Final = {
    "mp4": "mp4",
    "m4v": "mp4",
    "ogv": "ogv",
    "ogg": "ogv",
    "webm": "webm",
    "mov": "mov",
    "mpg": "mpg",
    "mpeg": "mpg",
}
_CONTAINERS: Final = {
    "video/mp4": "mp4",
    "video/ogg": "ogv",
    "video/webm": "webm",
    "video/quicktime": "mov",
    "video/mpeg": "mpg",
}
_CC_BASIS: Final = {"CC0-1.0": RightsBasis.CC0, licenses.PD_MARK: RightsBasis.PD_MARK, "CC-PDDC": RightsBasis.PD_UNSPECIFIED}
_PREFERRED_LANGS: Final = ("en", "def")


def clip_id_from_record_id(record_id: str) -> str | None:
    """``/2051906/data_x`` to ``2051906~data_x`` (clip ids may not contain slashes); ``None`` for any other shape."""
    match = _RECORD_ID_RE.fullmatch(record_id)
    return f"{match.group(1)}~{match.group(2)}" if match else None


def record_id_from_clip_id(clip_id: str) -> str:
    dataset, local = clip_id.split("~", 1)
    return f"/{dataset}/{local}"


def record_url(clip_id: str) -> str:
    return f"{API}{record_id_from_clip_id(clip_id)}.json"


def _accept_search(body: JsonValue) -> bool:
    return isinstance(body, dict) and body.get("success") is not False and isinstance(body.get("items", []), list)


def _accept_record(body: JsonValue) -> bool:
    return isinstance(body, dict) and body.get("success") is not False and isinstance(body.get("object"), dict)


def _first(values: Iterable[str] | None) -> str | None:
    for value in values or ():
        text = " ".join(value.split()) if isinstance(value, str) else ""
        if text:
            return text
    return None


def _lang_first(values: Mapping[str, list[str]] | None) -> str | None:
    """The first value in English, then without a language, then in any language."""
    if not values:
        return None
    for lang in _PREFERRED_LANGS:
        if (text := _first(values.get(lang))) is not None:
            return text
    return next((text for vals in values.values() if (text := _first(vals)) is not None), None)


def _strip_hash(value: str | None) -> str | None:
    # Europeana's own proxy marks normalised dates with a leading "#" ("#1956-04-14").
    return (value.lstrip("#")[:32] or None) if value else None


# --- rights ----------------------------------------------------------------------------------------------------------


def _map_rights(uri: str) -> tuple[str, RightsBasis, str | None] | None:
    mapped = licenses.from_cc_url(uri)
    if mapped is None:
        return None  # rightsstatements.org, Europeana's legacy rights pages and anything else: unknown
    license_id, version = mapped
    return license_id, _CC_BASIS.get(license_id, RightsBasis.CC_LICENSE), version


def _restrictiveness(license_id: str, basis: RightsBasis) -> tuple[bool, bool, bool, bool]:
    commercial, derivatives, attribution, share_alike = licenses.flags_for(license_id, basis)
    return commercial is not True, derivatives is not True, share_alike is not False, attribution is not False


def rights_license(uris: Sequence[str], parts: AttributionParts) -> License:
    """Map a record's ``edm:rights`` URIs. The most restrictive licence wins, so a permissive field never upgrades
    restrictive evidence: an NC or ND licence is kept even next to an unrecognised URI (``commercial_use=false`` is
    stronger evidence than unknown); otherwise anything unrecognised makes the whole record unknown."""
    unique = list(dict.fromkeys(u.strip() for u in uris if u.strip()))
    statement = f"Europeana rights URIs differ: {', '.join(unique)}" if len(unique) > 1 else None
    mapped = [_map_rights(uri) for uri in unique]
    candidates = [m for m in mapped if m is not None]
    restrictive = [m for m in candidates if licenses.is_restrictive(m[0], m[1])]
    if restrictive:
        candidates = restrictive
    elif not unique or len(candidates) < len(mapped):
        return licenses.unknown_license(parts, source_statement=statement or (unique[0] if unique else None))
    license_id, basis, version = max(candidates, key=lambda m: _restrictiveness(m[0], m[1]))
    return licenses.build_license(
        license_id=license_id,
        basis=basis,
        confidence=Confidence.EXPLICIT_PER_ITEM,
        parts=parts,
        version=version,
        source_statement=statement,
    )


# --- wire models -----------------------------------------------------------------------------------------------------


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _Item(_Wire):
    id: str
    type: str | None = None
    title: list[str] = []
    dcTitleLangAware: dict[str, list[str]] = {}
    dcCreator: list[str] = []
    dcCreatorLangAware: dict[str, list[str]] = {}
    dataProvider: list[str] = []
    rights: list[str] = []
    edmIsShownBy: list[str] = []
    edmPreview: list[str] = []
    year: list[str] = []


class _LangMap(_Wire):
    # Any language key; "def" holds values without a language.
    model_config = ConfigDict(extra="allow")

    def values_map(self) -> dict[str, list[str]]:
        extra = self.model_extra or {}
        return {k: [x for x in v if isinstance(x, str)] for k, v in extra.items() if isinstance(v, list)}


class _WebResource(_Wire):
    about: str
    ebucoreHasMimeType: str | None = None
    ebucoreWidth: int | None = None
    ebucoreHeight: int | None = None
    ebucoreDuration: str | int | None = None
    ebucoreFileByteSize: int | None = None
    webResourceEdmRights: _LangMap | None = None


class _Aggregation(_Wire):
    edmRights: _LangMap | None = None
    edmIsShownBy: str | None = None
    edmDataProvider: _LangMap | None = None
    webResources: list[_WebResource] = []


class _Proxy(_Wire):
    europeanaProxy: bool = False
    lineage: list[str] | None = None  # set on proxies Europeana derived itself (machine translations)
    dcTitle: _LangMap | None = None
    dcCreator: _LangMap | None = None
    dctermsCreated: _LangMap | None = None
    year: _LangMap | None = None


class _Organization(_Wire):
    about: str
    prefLabel: _LangMap | None = None


class _EuropeanaAggregation(_Wire):
    edmPreview: str | None = None


class _Record(_Wire):
    about: str
    type: str | None = None
    aggregations: list[_Aggregation] = []
    proxies: list[_Proxy] = []
    organizations: list[_Organization] = []
    europeanaAggregation: _EuropeanaAggregation | None = None


def _lang(value: _LangMap | None) -> dict[str, list[str]]:
    return value.values_map() if value is not None else {}


def _all_values(value: _LangMap | None) -> list[str]:
    return [v for vals in _lang(value).values() for v in vals]


def _positive(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def _duration_s(value: str | int | None) -> float | None:
    text = str(value).strip() if value is not None else ""
    return int(text) / 1000 if text.isdigit() and int(text) > 0 else None


# --- provider --------------------------------------------------------------------------------------------------------


class EuropeanaProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="europeana",
        name=SOURCE_NAME,
        homepage="https://www.europeana.eu",
        terms_url="https://pro.europeana.eu/page/api-terms-of-use",
        license_summary="Per-item rights statements from European archives (Openbeelden, filmportal.de); only open licences searched",
        protocol_version=PROTOCOL_VERSION,
        requires_key=ENV_VAR,
        default_enabled=True,
        paging=Paging.OFFSET,
        max_page_size=100,
        max_offset=PAGING_CAP,
        max_concurrency=2,
        min_interval_s=0.2,
        timeout_s=None,
        download_host_suffixes=("openbeelden.nl", "filmportal.de"),
        clip_id_pattern=r"[0-9A-Za-z_]{1,64}~[0-9A-Za-z_.-]{1,200}",
        media_types=frozenset({MediaType.VIDEO}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)
        self.__key = settings.api_key(ENV_VAR)

    def __repr__(self) -> str:
        return f"{type(self).__name__}()"

    def _require_key(self) -> str:
        if self.__key is None:
            raise ProviderError(ErrorCode.MISSING_API_KEY, source=self.info.id, env_var=ENV_VAR)
        return self.__key

    def _rejected(self) -> ProviderError:
        return ProviderError(ErrorCode.API_KEY_REJECTED, source=self.info.id, env_var=ENV_VAR)

    def _shape_error(self) -> ProviderError:
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    def _media_url(self, url: str | None) -> str | None:
        """An HTTPS URL of a file on an allowlisted host (``http://`` is upgraded only for those hosts), else ``None``."""
        if not url:
            return None
        parts = urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return None
        candidate = urlunsplit(("https", parts.netloc, quote(parts.path, safe="/%:@!$&'()*+,;=~"), parts.query, ""))
        return candidate if host_allowed(httpx.URL(candidate), self.info.download_host_suffixes) else None

    @staticmethod
    def _extension(url: str) -> str | None:
        name = urlsplit(url).path.rsplit("/", 1)[-1]
        return _VIDEO_EXTENSIONS.get(name.rsplit(".", 1)[-1].lower()) if "." in name else None

    @staticmethod
    def _https(url: str | None) -> str | None:
        return url if url and url.startswith("https://") else None

    # --- search --------------------------------------------------------------------------------------------------

    def _item_clip(self, item: _Item) -> Clip | None:
        clip_id = clip_id_from_record_id(item.id)
        if clip_id is None:
            return None
        title = _lang_first(item.dcTitleLangAware) or _first(item.title) or clip_id
        page_url = ITEM_PAGE + record_id_from_clip_id(clip_id)
        creator = _first(item.dataProvider)
        author = _lang_first(item.dcCreatorLangAware) or _first(item.dcCreator) or creator
        media = self._media_url(_first(item.edmIsShownBy))
        unusable = None
        if (item.type or "VIDEO").upper() != "VIDEO":
            unusable = f"not a video ({item.type})"
        elif media is None or self._extension(media) is None:
            unusable = NO_DIRECT_FILE
        parts = AttributionParts(title=title, author=author, source_name=SOURCE_NAME, page_url=page_url)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            unusable_reason=unusable,
            title=title,
            thumbnail_url=self._https(_first(item.edmPreview)),
            page_url=page_url,
            creator=creator,
            date=_first(item.year),
            license=rights_license(item.rights, parts),
        )

    async def search(self, request: ProviderSearch) -> ProviderPage:
        key = self._require_key()
        if request.offset >= PAGING_CAP:
            return self._deep_paging_page()
        rows = min(request.size, self.info.max_page_size, PAGING_CAP - request.offset)
        params: dict[str, str | int] = {
            "wskey": key,
            "query": " ".join(request.query.split()) or "*",
            **_SEARCH_PARAMS,
            "start": request.offset + 1,
            "rows": rows,
        }
        try:
            body = await self._http.get_json(
                self.info.id, self._politeness, SEARCH_URL, params=params, deadline=request.deadline, accept=_accept_search, error_body=True
            )
        except HttpStatusError as exc:
            if exc.status in (401, 403):
                raise self._rejected() from None
            if exc.status == 400 and isinstance(exc.body, dict) and exc.body.get("code") == DEEP_PAGING_CODE:
                return self._deep_paging_page()
            raise
        if not isinstance(body, dict):  # pragma: no cover - _accept_search already rejects non-object bodies
            raise self._shape_error()
        raw_items = body.get("items", [])
        if not isinstance(raw_items, list):  # pragma: no cover - _accept_search already rejects this
            raise self._shape_error()
        clips: list[Clip] = []
        for position, raw in enumerate(raw_items):
            try:
                clip = self._item_clip(_Item.model_validate(raw))
            except ValidationError:
                clip = None
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        total = body.get("totalResults")
        total = total if isinstance(total, int) and not isinstance(total, bool) else None
        native = len(raw_items)
        exhausted = native < rows or (total is not None and request.offset + native >= total)
        return ProviderPage(clips=tuple(clips), native_count=native, exhausted=exhausted, total=total)

    # --- details -------------------------------------------------------------------------------------------------

    async def _record(self, clip_id: str) -> _Record:
        params: dict[str, str | int] = {"wskey": self._require_key()}
        try:
            body = await self._http.get_json(self.info.id, self._politeness, record_url(clip_id), params=params, accept=_accept_record)
        except HttpStatusError as exc:
            if exc.status in (401, 403):
                raise self._rejected() from None
            if exc.status in (400, 404):
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            raise
        try:
            return _Record.model_validate(body.get("object") if isinstance(body, dict) else None)
        except ValidationError:
            raise self._shape_error() from None

    def _web_resources(self, record: _Record) -> dict[str, _WebResource]:
        """Every media URL of the record, with the technical metadata of all aggregations merged per URL."""
        merged: dict[str, dict[str, object]] = {}
        for aggregation in record.aggregations:
            if aggregation.edmIsShownBy:
                merged.setdefault(aggregation.edmIsShownBy, {"about": aggregation.edmIsShownBy})
            for resource in aggregation.webResources:
                fields = merged.setdefault(resource.about, {"about": resource.about})
                for name, value in resource.model_dump(exclude_none=True).items():
                    fields.setdefault(name, value)
        return {url: _WebResource.model_validate(fields) for url, fields in merged.items()}

    def _renditions(self, resources: Mapping[str, _WebResource]) -> list[tuple[Rendition, _WebResource]]:
        found: list[tuple[Rendition, _WebResource]] = []
        ids: set[str] = set()
        for resource in resources.values():
            url = self._media_url(resource.about)
            if url is None:
                continue
            mime = (resource.ebucoreHasMimeType or "").split(";", 1)[0].strip().lower()
            container = _CONTAINERS.get(mime) or (mime.rsplit("/", 1)[-1] if mime.startswith("video/") else None)
            if mime and not mime.startswith("video/"):
                continue
            container = container or self._extension(url)
            if container is None:
                continue
            height = _positive(resource.ebucoreHeight)
            base = f"{height}p" if height else "original"
            rendition_id, n = base, 2
            while rendition_id in ids:
                rendition_id, n = f"{base}-{n}", n + 1
            ids.add(rendition_id)
            rendition = Rendition(
                id=rendition_id,
                url=url,
                container=container,
                width=_positive(resource.ebucoreWidth),
                height=height,
                bytes=_positive(resource.ebucoreFileByteSize),
            )
            found.append((rendition, resource))
        return found

    def _record_clip(self, clip_id: str, record: _Record) -> ClipDetails:
        resources = self._web_resources(record)
        renditions = self._renditions(resources)
        proxies = sorted(record.proxies, key=lambda p: (p.europeanaProxy, p.lineage is not None))  # the provider's own proxy first
        title = next((t for p in proxies if (t := _lang_first(_lang(p.dcTitle)))), None) or clip_id
        page_url = ITEM_PAGE + record_id_from_clip_id(clip_id)
        labels = {org.about: _lang_first(_lang(org.prefLabel)) for org in record.organizations}
        provider_uri = next((_first(_all_values(a.edmDataProvider)) for a in record.aggregations if a.edmDataProvider), None)
        creator = labels.get(provider_uri or "") or SOURCE_NAME
        author = next((a for p in proxies if (a := _lang_first(_lang(p.dcCreator)))), None) or creator
        date = next(
            (d for p in record.proxies if (d := _lang_first(_lang(p.year)) or _lang_first(_lang(p.dctermsCreated)))),
            None,
        )
        rights = [uri for a in record.aggregations for uri in _all_values(a.edmRights)]
        rights += [uri for _r, res in renditions for uri in _all_values(res.webResourceEdmRights)]
        parts = AttributionParts(title=title, author=author, source_name=SOURCE_NAME, page_url=page_url)
        first = renditions[0] if renditions else None
        preview = record.europeanaAggregation.edmPreview if record.europeanaAggregation else None
        clip = Clip(
            source=self.info.id,
            clip_id=clip_id,
            unusable_reason=None if renditions else NO_DIRECT_FILE,
            title=title,
            duration_s=_duration_s(first[1].ebucoreDuration) if first else None,
            width=first[0].width if first else None,
            height=first[0].height if first else None,
            thumbnail_url=self._https(preview),
            page_url=page_url,
            creator=creator,
            date=_strip_hash(date),
            license=rights_license(rights, parts),
        )
        return ClipDetails(clip=clip, renditions=tuple(r for r, _res in renditions))

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        self._require_key()
        record = await self._record(clip_id)
        return self._record_clip(clip_id, record)

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = EuropeanaProvider
