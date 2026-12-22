"""NASA Image and Video Library provider (``images-api.nasa.gov``): videos and still images.

Video search returns no duration or resolution; details read them from the per-asset ``metadata.json``. Image search
carries the original's frame size in its ``rel=canonical`` link. Rights are a source default (US government work)
refined by the free-text credits and the copyright fields NASA attaches to each record.
"""

import asyncio
import html
import json
import re
from collections.abc import Sequence
from typing import ClassVar, Final
from urllib.parse import quote, urlunsplit

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, HttpStatusError, split_url, url_allowed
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
# Image assets: ``~thumb`` (the search preview) is not offered; an original may be TIFF (picked only explicitly).
_IMAGE_RENDITION_RE: Final = re.compile(r"~(orig|large|medium|small)\.(jpe?g|png|gif|webp|tiff?)$", re.IGNORECASE)
_IMAGE_RENDITION_ORDER: Final = ("orig", "large", "medium", "small")
_MEDIA_TYPES: Final = {"video": MediaType.VIDEO, "image": MediaType.IMAGE}
# NASA's own pointer to its media guidelines, present in the copyright fields of most photos. It states no third
# party's rights. Only the two known guideline pages count, and the URL must end there: text glued to it, another path
# or another host is rights text of its own.
_GUIDELINES_POINTER_RE: Final = re.compile(
    r"for\s+copyright\s+and\s+restrictions\s+refer\s+to\s*[-:\u2013]?\s*https?://(?:www\.)?nasa\.gov/"
    r"(?:multimedia/guidelines(?:/index\.html)?|nasa-brand-center/images-and-media)/?\.?(?=\s|$)",
    re.IGNORECASE,
)
# A rights field is accepted only when it is recognised in full. These words turn a name into an organisation.
_NEUTRAL_RIGHTS: Final = frozenset({"public domain", "released to public", "no copyright", "not copyrighted", "none", "n/a", "na"})
_CREDIT_LABEL_RE: Final = re.compile(r"^(?:(?:photo|image|video|mandatory)\s*)?(?:credits?|courtesy(?:\s+of)?)?\s*:?\s*", re.IGNORECASE)
_NASA_PARTY_RE: Final = re.compile(
    r"NASA(?:['\u2019]s)?(?:[ -](?:HQ|Headquarters|JSC|KSC|GSFC|MSFC|LaRC|ARC|AFRC|GRC|SSC|WFF"
    r"|(?:Johnson|Kennedy|Goddard|Marshall|Langley|Ames|Armstrong|Dryden|Glenn|Stennis|Wallops)"
    r"(?: (?:(?:Space Flight|Space|Flight Research|Research) Center|Flight Facility))?))?"
)
_PERSON_RE: Final = re.compile(r"[A-Z][\w'\u2019-]*\.?(?: [A-Z]\.)? [A-Z][\w'\u2019-]*\.?")
_ORG_WORD_RE: Final = re.compile(
    r"\b(?:agency|archives?|associates|center|centre|collection|company|corp|corporation|films?|foundation|gallery|geographic"
    r"|group|images?|inc|institute|laborator(?:y|ies)|labs?|llc|ltd|magazine|media|museum|national|network|news|observatory"
    r"|photos?|photography|pictures|press|productions?|rights|society|solutions|space|studios?|systems|technologies|television"
    r"|tv|usage|use|video)\b",
    re.IGNORECASE,
)
_AUTHOR_MAX: Final = 80
UNCHECKED_STATEMENT: Final = "NASA's metadata file could not be read, so its copyright and use-restriction fields were not checked."
# Metadata fields that may carry a rights statement or a credit (exiftool names; never the ICC profile's copyright).
_RIGHTS_FIELDS: Final = (
    "XMP:Rights",
    "EXIF:Copyright",
    "IPTC:CopyrightNotice",
    "AVAIL:Copyright",
    "XMP:UsageTerms",
    "XMP:Instructions",
    "IPTC:SpecialInstructions",
)
_CREDIT_FIELDS: Final = ("XMP:Credit", "IPTC:Credit")
_NO_RESTRICTIONS: Final = frozenset({"", "none", "n/a", "na"})
_DISPLAY_CREDIT_END: Final = re.compile(r"<|\s{2,}")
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
    width: int | None = None
    height: int | None = None
    size: int | None = None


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


def _last_credit(description: str | None) -> str | None:
    if not description:
        return None
    matches = _CREDIT_RE.findall(description)
    return matches[-1] if matches else None


def credit_line(description: str | None) -> str | None:
    """The last ``Credit:`` / ``Image credit:`` / ``Video credit:`` segment of a description, if any.

    The segment runs to the end of its line, so in a one-line HTML description it may carry trailing text; it is used
    whole to look for third parties (more text can only add restrictive evidence), and ``display_credit`` names the
    author.
    """
    raw = _last_credit(description)
    return None if raw is None else _clean(raw.strip().rstrip("."))


def display_credit(description: str | None) -> str | None:
    """The credit for attribution: the last credit segment up to the first HTML tag or paragraph gap, unescaped."""
    raw = _last_credit(description)
    if raw is None:
        return None
    return _clean(html.unescape(_DISPLAY_CREDIT_END.split(raw.strip(), maxsplit=1)[0]).rstrip("."))


def _is_nasa_credit(text: str) -> bool:
    """NASA itself, alone or with staff names or JPL ("NASA/Bill Ingalls"); every party must be recognised."""
    parties = licenses.credit_parties(_CREDIT_LABEL_RE.sub("", text.strip(" ().|-")).strip(" ()"))
    if not any(_NASA_PARTY_RE.fullmatch(p) for p in parties) or licenses.has_copyright_notice(text):
        return False
    return all(
        _NASA_PARTY_RE.fullmatch(p) or licenses.is_contractor(p) or (_PERSON_RE.fullmatch(p) and not _ORG_WORD_RE.search(p))
        for p in parties
    )


def rights_beside_pointer(text: str) -> str:
    """What a rights field says besides NASA's pointer to its media guidelines."""
    return " ".join(_GUIDELINES_POINTER_RE.sub(" ", text).split())


def rights_are_neutral(text: str, media_type: MediaType) -> bool:
    """Whether a rights field, read in full, leaves NASA's public-domain default intact.

    Neutral: the guidelines pointer, a NASA credit, or an explicit "public domain". Anything unrecognised is not. For
    video a field holding the pointer *and* other text is never neutral, whatever the text: v0.2 downgraded those
    records, and a rule change must not loosen them.
    """
    rest = rights_beside_pointer(text)
    if not rest:
        return True
    if media_type is not MediaType.IMAGE and licenses.has_copyright_notice(text):
        return False
    return rest.strip(" .").lower() in _NEUTRAL_RIGHTS or _is_nasa_credit(rest)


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
    parts = split_url(url)
    scheme = "https" if parts.scheme == "http" else parts.scheme
    return urlunsplit((scheme, parts.netloc, quote(parts.path, safe="/~%:@!$&'()*+,;="), parts.query, ""))


def _text(value: JsonValue) -> str | None:
    return " ".join(value.split()) if isinstance(value, str) and value.strip() else None


def _texts(value: JsonValue) -> tuple[str, ...]:
    """Every statement of a metadata field. A list is read element by element; any other non-string value is kept as
    JSON, which no rule recognises, so it counts against the item instead of being ignored."""
    if value is None:
        return ()
    if isinstance(value, list):
        return tuple(text for item in value for text in _texts(item))
    if isinstance(value, str):
        return (text,) if (text := _text(value)) else ()
    return (json.dumps(value),)


def _first_int(fields: dict[str, JsonValue], *keys: str) -> int | None:
    return next((n for key in keys if (n := _positive_int(fields.get(key))) is not None), None)


class _Metadata:
    """The fields of an asset's ``metadata.json`` that the provider uses; any of them may be missing."""

    def __init__(self, body: JsonValue = None) -> None:
        self.checked = isinstance(body, dict)
        fields = body if isinstance(body, dict) else {}
        self.duration_s = parse_duration(fields.get("QuickTime:Duration"))
        self.width = _first_int(fields, "QuickTime:ImageWidth", "File:ImageWidth", "EXIF:ExifImageWidth")
        self.height = _first_int(fields, "QuickTime:ImageHeight", "File:ImageHeight", "EXIF:ExifImageHeight")
        self.bytes = parse_size(fields.get("File:FileSize"))
        self.rights = tuple(text for key in _RIGHTS_FIELDS for text in _texts(fields.get(key)))
        self.restrictions = "; ".join(t for t in _texts(fields.get("AVAIL:UseRestrictions")) if t.lower() not in _NO_RESTRICTIONS) or None
        self.credits = tuple(text for key in _CREDIT_FIELDS for text in _texts(fields.get(key)))

    def restrictive_rights(self, media_type: MediaType) -> tuple[str, ...]:
        """Rights fields that are not neutral; evidence in any field counts, not only in the first."""
        return tuple(text for text in self.rights if not rights_are_neutral(text, media_type))

    def statement(self, media_type: MediaType) -> str | None:
        if not self.checked:
            return UNCHECKED_STATEMENT
        shown = (*self.restrictive_rights(media_type), *self.rights)[:1]
        parts = [*shown, *([f"Use restrictions: {self.restrictions}"] if self.restrictions else [])]
        return " / ".join(parts) or None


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
        media_types=frozenset({MediaType.VIDEO, MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    # --- mapping -------------------------------------------------------------------------------------------------

    def _page_url(self, nasa_id: str) -> str:
        return PAGE_URL + quote(nasa_id, safe="")

    def _license(self, data: _NasaData, title: str, page_url: str, metadata: _Metadata | None) -> License:
        meta = metadata or _Metadata()
        media_type = _MEDIA_TYPES.get((data.media_type or "").lower(), MediaType.VIDEO)
        rights = meta.restrictive_rights(media_type)
        credits = (
            credit_line(data.description),
            *courtesy_lines(data.description),
            _clean(data.secondary_creator),
            _clean(data.photographer),
            *(_clean(c) for c in meta.credits),
            *(rest for text in rights if len(rest := rights_beside_pointer(text).strip(" .")) <= _AUTHOR_MAX),
        )
        caveats = set(_BASE_CAVEATS) | licenses.credit_caveats((*credits, *meta.rights))
        notices = (data.description, *meta.credits)
        if (
            rights
            or meta.restrictions
            or any(licenses.has_copyright_notice(text) or licenses.has_restriction_notice(text) for text in notices)
        ):
            caveats.add(Caveat.THIRD_PARTY_CONTENT)
        if (data.center or "").strip().upper() == "JPL":
            caveats.add(Caveat.CONTRACTOR_MADE)
        license_id, basis, note = licenses.US_GOV_PD, RightsBasis.US_GOV_WORK, licenses.US_GOV_NOTE
        author = display_credit(data.description)
        if caveats & _DOWNGRADE_CAVEATS:
            # JPL, contractor or partner material: NASA's media guidelines (credit required), never a US government work.
            license_id, basis = licenses.NASA_MEDIA_GUIDELINES, RightsBasis.AGENCY_POLICY
            note = NASA_POLICY_NOTE if Caveat.CONTRACTOR_MADE in caveats else THIRD_PARTY_NOTE
            # Credit the party that triggered the downgrade when there is no explicit credit line.
            author = author or next((c for c in credits[1:] if c and licenses.credit_caveats([c])), None)
        parts = AttributionParts(title=title, author=author or SOURCE_NAME, source_name=SOURCE_NAME, page_url=page_url)
        # Fields that were asked for and could not be read may hold a restriction, so the claim rests on less evidence.
        confidence = Confidence.INFERRED if metadata is not None and not metadata.checked else Confidence.SOURCE_DEFAULT
        return licenses.build_license(
            license_id=license_id,
            basis=basis,
            confidence=confidence,
            parts=parts,
            caveats=caveats,
            jurisdiction_note=note,
            source_statement=metadata.statement(media_type) if metadata is not None else None,
        )

    def _clip(self, item: _NasaItem, metadata: _Metadata | None = None, lane: MediaType | None = None) -> Clip | None:
        """Map one record; ``None`` when its id is unsafe (search then returns an ``unusable_clip`` placeholder).

        ``lane`` is the media type searched for; a record of another type is unusable there. Without a lane (details)
        the record's own ``media_type`` decides.
        """
        data = item.data[0]
        try:
            clip_id = validate_clip_id(self.info, data.nasa_id)
        except OpenFootageError:
            return None
        meta = metadata or _Metadata()
        title = _clean(data.title) or clip_id
        native_type = (data.media_type or (lane or MediaType.VIDEO).value).lower()
        media_type = _MEDIA_TYPES.get(native_type)
        if lane is not None:
            unusable = None if media_type is lane else f"not {'a video' if lane is MediaType.VIDEO else 'an image'} ({native_type})"
            media_type = lane
        else:
            unusable = None if media_type is not None else f"not a video or image ({native_type})"
        media_type = media_type or MediaType.VIDEO
        width, height = meta.width, meta.height
        if media_type is MediaType.IMAGE:
            canonical = next((link for link in item.links if link.rel == "canonical"), None)
            if canonical is not None and canonical.width and canonical.height:
                width, height = canonical.width, canonical.height
        page_url = self._page_url(clip_id)
        thumbnail = next((_https(link.href) for link in item.links if link.rel == "preview"), None) or None
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=media_type,
            unusable_reason=unusable,
            title=title,
            description=licenses.strip_html(data.description or "", max_len=DESCRIPTION_MAX) or None,
            duration_s=meta.duration_s if media_type is MediaType.VIDEO else None,
            width=width,
            height=height,
            thumbnail_url=thumbnail if thumbnail is not None and thumbnail.startswith("https://") else None,
            page_url=page_url,
            creator=_clean(data.secondary_creator) or _clean(data.photographer) or SOURCE_NAME,
            date=data.date_created[:10] if data.date_created else None,
            license=self._license(data, title, page_url, metadata),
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
        params: dict[str, str | int] = {"q": request.query, "media_type": request.media_type.value, "page": page, "page_size": page_size}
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
            clip = self._clip(item, lane=request.media_type) if item is not None else None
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
        # No media_type filter: ids are unique across media types, and the record's own type decides the clip's.
        params: dict[str, str | int] = {"nasa_id": clip_id}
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
            if not url_allowed(url, self.info.download_host_suffixes):
                return _Metadata()
            return _Metadata(await self._http.get_json(self.info.id, self._politeness, url))
        except OpenFootageError:
            return _Metadata()

    def _renditions(
        self,
        hrefs: Sequence[str],
        metadata: _Metadata,
        media_type: MediaType = MediaType.VIDEO,
        links: Sequence[_NasaLink] = (),
    ) -> tuple[Rendition, ...]:
        """Renditions of one media type; image sizes come from the record's links, the original's from metadata."""
        pattern, order = (
            (_IMAGE_RENDITION_RE, _IMAGE_RENDITION_ORDER) if media_type is MediaType.IMAGE else (_RENDITION_RE, _RENDITION_ORDER)
        )
        sizes = {_https(link.href): link for link in links} if media_type is MediaType.IMAGE else {}
        found: dict[str, Rendition] = {}
        for href in hrefs:
            url = _https(href)
            match = pattern.search(url)
            if match is None or not url_allowed(url, self.info.download_host_suffixes):
                continue
            rendition_id, container = match.group(1).lower(), match.group(2).lower()
            if rendition_id in found:
                continue  # the asset list repeats ~orig.mp4 / ~orig.jpg
            link = sizes.get(url)
            width, height, size = (link.width, link.height, link.size) if link is not None else (None, None, None)
            if rendition_id == "orig":
                width, height, size = width or metadata.width, height or metadata.height, size or metadata.bytes
            found[rendition_id] = Rendition(id=rendition_id, url=url, container=container, width=width, height=height, bytes=size)
        return tuple(found[r] for r in order if r in found)

    async def details(self, clip_id: str) -> ClipDetails:
        clip_id = validate_clip_id(self.info, clip_id)
        record, hrefs, metadata = await asyncio.gather(self._record(clip_id), self._asset_hrefs(clip_id), self._metadata(clip_id))
        clip = self._clip(record, metadata)
        if clip is None:  # pragma: no cover - the record's id equals the already validated clip id
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        renditions = self._renditions(hrefs, metadata, clip.media_type, record.links)
        if clip.media_type is MediaType.IMAGE:
            orig = next((r for r in renditions if r.id == "orig"), None)
            if orig is not None and orig.width and orig.height:
                clip = clip.model_copy(update={"width": orig.width, "height": orig.height})
        return ClipDetails(clip=clip, renditions=renditions)

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        if details.clip.media_type is MediaType.IMAGE:
            # Largest web-renderable image for best (a TIFF original only when asked for by id).
            chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=MediaType.IMAGE)
            return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)
        by_id = {r.id: r for r in details.renditions}
        preferred: Rendition | None = None
        if rendition == "best":
            preferred = by_id.get("orig")
        elif rendition == "smallest":
            preferred = next((by_id[r] for r in _SMALLEST_ORDER if r in by_id), None)
        video = preferred or pick_rendition(details.renditions, rendition, source=self.info.id)
        return DownloadTarget(url=video.url, rendition=video, suggested_ext=video.container)


PROVIDER: Final[ProviderFactory] = NasaProvider
