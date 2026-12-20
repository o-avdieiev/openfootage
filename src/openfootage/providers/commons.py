"""Wikimedia Commons provider.

Searches the File namespace with CirrusSearch (``generator=search`` with ``filetype:video``) and reads per-file
license data from ``extmetadata``. Commons serves some errors (``cirrussearch-too-busy-error``) with HTTP 200, so
every request passes an ``accept`` check that keeps such bodies out of the cache and retries them like a 503.
"""

import re
from typing import ClassVar, Final
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient
from openfootage.licenses import AttributionParts, strip_html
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

API_URL: Final = "https://commons.wikimedia.org/w/api.php"
PAGE_URL: Final = "https://commons.wikimedia.org/wiki/"
SOURCE_NAME: Final = "Wikimedia Commons"
FILE_PREFIX: Final = "File:"
OFFSET_TOO_LARGE: Final = "cirrussearch-offset-too-large"

EXTMETADATA_FIELDS: Final = (
    "LicenseShortName",
    "LicenseUrl",
    "License",
    "AttributionRequired",
    "Copyrighted",
    "NonFree",
    "Restrictions",
    "Artist",
    "Credit",
    "ImageDescription",
    "DateTimeOriginal",
    "ObjectName",
)
_BASE_PARAMS: Final[dict[str, str | int]] = {
    "action": "query",
    "format": "json",
    "formatversion": 2,
    "iiprop": "url|size|mime|mediatype|extmetadata",
    "iiextmetadatafilter": "|".join(EXTMETADATA_FIELDS),
    "iiextmetadatalanguage": "en",
    "iiurlwidth": 320,
}

# Any "name:value" token is a CirrusSearch keyword (filetype:, insource:, intitle:, deepcat:, ...) or a namespace
# prefix (File:, Category:). They are removed so a caller cannot change the namespace or the media type.
_KEYWORD_RE: Final = re.compile(r'(?<!\S)-?[A-Za-z][A-Za-z_-]*:(?:"[^"]*"?|\S*)')
_RESTRICTION_CAVEATS: Final = {
    "trademarked": Caveat.TRADEMARK_INSIGNIA,
    "insignia": Caveat.TRADEMARK_INSIGNIA,
    "personality": Caveat.PUBLICITY_LIKENESS,
}
# Public-domain logos and lettering are still trademarks.
_LOGO_LICENSES: Final = ("pd-textlogo", "pd-logo")
DESCRIPTION_MAX: Final = 500
_CONTAINERS: Final = {
    "video/webm": "webm",
    "application/ogg": "ogv",
    "video/ogg": "ogv",
    "video/quicktime": "mov",
    "video/mp4": "mp4",
    "video/mpeg": "mpg",
}
_DASH: Final = "application/dash+xml"
_URL_BASIS: Final = {"CC0-1.0": RightsBasis.CC0, licenses.PD_MARK: RightsBasis.PD_MARK, "CC-PDDC": RightsBasis.PD_UNSPECIFIED}


def clean_query(query: str) -> str:
    """Remove search keywords and namespace prefixes from a user query, keeping the plain words."""
    return " ".join(_KEYWORD_RE.sub(" ", query).split())


def strip_tracking(url: str) -> str:
    """Drop ``utm_*`` parameters and force ``https``; Commons adds tracking parameters to file URLs."""
    if url.startswith("//"):
        url = "https:" + url
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.startswith("utm_")]
    return urlunsplit(("https", parts.netloc, parts.path, urlencode(query), parts.fragment))


def _accept(body: JsonValue) -> bool:
    """Reject non-object bodies and HTTP-200 error bodies, except the deterministic deep-paging error that ``search`` reports itself."""
    if not isinstance(body, dict):
        return False
    if "error" not in body:
        return True
    error = body["error"]
    return isinstance(error, dict) and error.get("code") == OFFSET_TOO_LARGE


def _container(mime: str | None) -> str:
    base = (mime or "").split(";", 1)[0].strip().lower()
    return _CONTAINERS.get(base) or base.rsplit("/", 1)[-1] or "bin"


# --- wire models -----------------------------------------------------------------------------------------------------


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _MetaValue(_Wire):
    value: str | int | float | bool | None = None


class _Derivative(_Wire):
    src: str
    type: str
    width: int | None = None
    height: int | None = None


class _VideoInfo(_Wire):
    derivatives: list[_Derivative] = []


class _ImageInfo(_Wire):
    url: str
    descriptionurl: str | None = None
    thumburl: str | None = None
    mime: str | None = None
    mediatype: str | None = None
    size: int | None = None
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    extmetadata: dict[str, _MetaValue] = {}

    def meta(self, key: str) -> str:
        entry = self.extmetadata.get(key)
        return "" if entry is None or entry.value is None else str(entry.value).strip()


class _Page(_Wire):
    title: str | None = None
    index: int | None = None
    missing: bool = False
    invalid: bool = False
    imageinfo: list[_ImageInfo] = []
    videoinfo: list[_VideoInfo] = []


class _Query(_Wire):
    pages: list[JsonValue] = []


class _Response(_Wire):
    error: dict[str, JsonValue] | None = None
    query: _Query | None = None
    continuation: dict[str, JsonValue] | None = Field(default=None, alias="continue")


# --- provider --------------------------------------------------------------------------------------------------------


class CommonsProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="commons",
        name=SOURCE_NAME,
        homepage="https://commons.wikimedia.org",
        terms_url="https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia",
        license_summary="Per-file Creative Commons licenses and public-domain tags, reviewed by the community",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.OFFSET,
        max_page_size=50,
        max_offset=10_000,
        max_concurrency=2,
        min_interval_s=0.2,
        timeout_s=None,
        download_host_suffixes=("upload.wikimedia.org",),
        clip_id_pattern=r"[^#<>\[\]|{}/:\\\x00-\x1f]{1,240}",
        media_types=frozenset({MediaType.VIDEO}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    def _shape_error(self) -> ProviderError:
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    async def _get(self, params: dict[str, str | int], deadline: float | None = None) -> _Response:
        body = await self._http.get_json(
            self.info.id, self._politeness, API_URL, params={**_BASE_PARAMS, **params}, deadline=deadline, accept=_accept
        )
        if not isinstance(body, dict):  # pragma: no cover - _accept already rejects non-object bodies
            raise self._shape_error()
        try:
            return _Response.model_validate(body)
        except ValidationError:
            raise self._shape_error() from None

    # --- protocol --------------------------------------------------------------------------------------------------

    async def search(self, request: ProviderSearch) -> ProviderPage:
        cap = self.info.max_offset or 0
        if request.offset >= cap:
            return self._deep_paging_page()
        params: dict[str, str | int] = {
            "generator": "search",
            "gsrsearch": f"{clean_query(request.query)} filetype:video".strip(),
            "gsrnamespace": 6,
            "gsrlimit": min(request.size, self.info.max_page_size, cap - request.offset),
            "gsroffset": request.offset,
            "prop": "imageinfo",
        }
        response = await self._get(params, request.deadline)
        if response.error is not None:
            return self._deep_paging_page()  # the only error body _accept lets through
        if response.query is None:
            return ProviderPage(clips=(), native_count=0, exhausted=True)
        raw_pages = response.query.pages
        pages: list[_Page | None] = []
        for raw in raw_pages:
            try:
                pages.append(_Page.model_validate(raw))
            except ValidationError:
                pages.append(None)  # malformed record: becomes an unusable placeholder, never dropped
        pages.sort(key=lambda p: len(raw_pages) if p is None or p.index is None else p.index)
        clips: list[Clip] = []
        for position, page in enumerate(pages):
            clip = self._clip(page) if page is not None else None
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "unusable record"))
        exhausted = response.continuation is None or "gsroffset" not in response.continuation
        return ProviderPage(clips=tuple(clips), native_count=len(raw_pages), exhausted=exhausted)

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        params: dict[str, str | int] = {"prop": "imageinfo|videoinfo", "viprop": "derivatives", "titles": FILE_PREFIX + clip_id}
        response = await self._get(params)
        if response.error is not None or response.query is None or len(response.query.pages) != 1:
            raise self._shape_error()
        try:
            page = _Page.model_validate(response.query.pages[0])
        except ValidationError:
            raise self._shape_error() from None
        clip = None if page.missing or page.invalid else self._clip(page)
        if clip is None:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        return ClipDetails(clip=clip, renditions=self._renditions(page))

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        renditions = (await self.details(clip_id)).renditions
        if rendition == "best" and renditions:
            chosen = renditions[0]  # the original upload
        elif rendition == "smallest" and renditions:
            derivatives = renditions[1:]
            chosen = min(derivatives, key=lambda r: r.height or 0) if derivatives else renditions[0]
        else:
            chosen = pick_rendition(renditions, rendition, source=self.info.id)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)

    # --- mapping ---------------------------------------------------------------------------------------------------

    def _clip(self, page: _Page) -> Clip | None:
        if page.title is None:
            return None
        try:
            clip_id = validate_clip_id(self.info, page.title.removeprefix(FILE_PREFIX))
        except OpenFootageError:
            return None
        stem = clip_id.rsplit(".", 1)[0] or clip_id
        fallback_url = PAGE_URL + quote(FILE_PREFIX + clip_id.replace(" ", "_"), safe=":")
        if not page.imageinfo:
            parts = AttributionParts(title=stem, author=None, source_name=SOURCE_NAME, page_url=fallback_url)
            return Clip(
                source=self.info.id,
                clip_id=clip_id,
                unusable_reason="no imageinfo",
                title=stem,
                page_url=fallback_url,
                license=licenses.unknown_license(parts),
            )
        info = page.imageinfo[0]
        title = strip_html(info.meta("ObjectName")) or stem
        described = info.descriptionurl
        page_url = described if described and described.startswith("https://") else fallback_url
        creator = strip_html(info.meta("Artist")) or strip_html(info.meta("Credit"), max_len=120) or None
        thumbnail = strip_tracking(info.thumburl) if info.thumburl else None
        mediatype = (info.mediatype or "").upper()
        parts = AttributionParts(title=title, author=creator, source_name=SOURCE_NAME, page_url=page_url)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            unusable_reason=None if mediatype == "VIDEO" else f"not a video ({mediatype or 'unknown'})",
            title=title,
            description=strip_html(info.meta("ImageDescription"), max_len=DESCRIPTION_MAX) or None,
            duration_s=info.duration,
            width=info.width,
            height=info.height,
            thumbnail_url=thumbnail,
            page_url=page_url,
            creator=creator,
            date=strip_html(info.meta("DateTimeOriginal"))[:32] or None,
            license=_license(info, parts),
        )

    def _renditions(self, page: _Page) -> tuple[Rendition, ...]:
        if not page.imageinfo:
            return ()
        info = page.imageinfo[0]
        original = Rendition(
            id="original",
            url=strip_tracking(info.url),
            container=_container(info.mime),
            width=info.width,
            height=info.height,
            bytes=info.size,
        )
        renditions = {original.id: original}
        for derivative in page.videoinfo[0].derivatives if page.videoinfo else []:
            if derivative.type.startswith(_DASH) or derivative.height is None:
                continue
            container = _container(derivative.type)
            rendition = Rendition(
                id=f"{container}-{derivative.height}p",
                url=strip_tracking(derivative.src),
                container=container,
                width=derivative.width,
                height=derivative.height,
            )
            renditions.setdefault(rendition.id, rendition)  # older files can carry two codecs at one height
        return tuple(renditions.values())


def _clean_license_url(url: str) -> str | None:
    """Return a CC URL without ``deed.*``/``legalcode`` and with a trailing slash; ``None`` for other hosts."""
    parts = urlsplit(url.strip())
    if parts.netloc not in ("creativecommons.org", "www.creativecommons.org"):
        return None
    segments = [s for s in parts.path.split("/") if s and s != "legalcode" and not s.startswith("deed")]
    return f"https://creativecommons.org/{'/'.join(segments)}/"


def _restrictions(value: str) -> tuple[set[Caveat], str | None]:
    caveats: set[Caveat] = set()
    others: list[str] = []
    for token in (t.strip().lower() for t in value.split("|")):
        if token in _RESTRICTION_CAVEATS:
            caveats.add(_RESTRICTION_CAVEATS[token])
        elif token:
            others.append(token)
    return caveats, ("Restrictions: " + ", ".join(others)) if others else None


def _license(info: _ImageInfo, parts: AttributionParts) -> License:
    short_name = info.meta("LicenseShortName")
    license_url = info.meta("LicenseUrl")
    caveats, statement = _restrictions(info.meta("Restrictions"))
    if info.meta("License").lower().startswith(_LOGO_LICENSES):
        caveats.add(Caveat.TRADEMARK_INSIGNIA)

    if info.meta("NonFree").lower() == "true":
        note = f"Marked non-free on Wikimedia Commons ({short_name})" if short_name else "Marked non-free on Wikimedia Commons"
        return licenses.unknown_license(parts, source_statement=note, caveats=caveats)
    mapped = licenses.from_commons_code(info.meta("License"))
    if mapped is None:
        by_url = licenses.from_cc_url(license_url) if license_url else None
        if by_url is not None:
            mapped = (by_url[0], _URL_BASIS.get(by_url[0], RightsBasis.CC_LICENSE), by_url[1])
        elif short_name.lower() == "public domain":
            mapped = (licenses.PD_UNSPECIFIED, RightsBasis.PD_UNSPECIFIED, None)
    if mapped is None:
        return licenses.unknown_license(parts, source_statement=short_name or statement, caveats=caveats)

    license_id, basis, version = mapped
    built = licenses.build_license(
        license_id=license_id,
        basis=basis,
        confidence=Confidence.EXPLICIT_PER_ITEM,
        parts=parts,
        url=_clean_license_url(license_url) if license_url and license_id.startswith("CC-") else None,
        version=version,
        caveats=caveats,
        jurisdiction_note=licenses.US_GOV_NOTE if basis is RightsBasis.US_GOV_WORK else None,
        source_statement=statement,
    )
    # Commons may only make attribution stricter than the license id implies.
    if info.meta("AttributionRequired").lower() == "true" and built.attribution_required is not True:
        built = built.model_copy(update={"attribution_required": True})
    return built


PROVIDER: Final[ProviderFactory] = CommonsProvider
