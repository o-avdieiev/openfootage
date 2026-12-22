"""Internet Archive provider: allowlisted film collections and NASA photos through the advanced search and metadata APIs."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import ClassVar, Final
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, HttpStatusError
from openfootage.licenses import AttributionParts
from openfootage.models import Caveat, Clip, ClipDetails, Confidence, License, MediaType, Rendition, RightsBasis
from openfootage.providers.base import (
    IMAGE_CONTAINERS,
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

SEARCH_URL: Final = "https://archive.org/advancedsearch.php"
METADATA_URL: Final = "https://archive.org/metadata"
DOWNLOAD_URL: Final = "https://archive.org/download"

# Only these collections are queried. Their uploads are curated well enough for uploader-asserted rights to be
# useful; open upload collections such as opensource_movies are not.
TRUSTED_COLLECTIONS: Final = ("prelinger", "FedFlix", "usgovfilms", "nasa")
# Still images come from the NASA collection only: other image collections are uploader-asserted at best.
TRUSTED_IMAGE_COLLECTIONS: Final = ("nasa",)
GOV_COLLECTIONS: Final = frozenset({"FedFlix", "usgovfilms"})
GOV_ID_PREFIXES: Final = ("gov.", "govntis.")
# C-SPAN programming is C-SPAN's copyright, whatever licence URL the uploader attached.
THIRD_PARTY_ID_PREFIXES: Final = ("org.c-span.",)

# Every pattern is anchored and needs a federal marker: a bare "Department of ..." is just as often a state, city or
# university department, so it never counts as a US government creator.
US_GOV_CREATOR_PATTERNS: Final = (
    re.compile(r"^United States\."),
    re.compile(r"^(?:United States|U\.S\.) (?:Department|Dept\.?) of "),
    re.compile(r"^U\.S\. (?:Congress|House|Senate)\b"),
    re.compile(r"^National Archives\b"),
)
# Curated rather than open-ended: each name is unambiguously a US federal body, matched as a whole prefix.
FEDERAL_AGENCIES: Final = (
    "National Aeronautics and Space Administration",
    "NASA",
    "National Park Service",
    "Federal Emergency Management Agency",
    "Bureau of Radiological Health",
    "Food and Drug Administration",
    "Federal Aviation Administration",
    "Federal Highway Administration",
    "Federal Civil Defense Administration",
    "Office of Civil Defense",
    "Atomic Energy Commission",
    "Tennessee Valley Authority",
    "Environmental Protection Agency",
    "Centers for Disease Control",
    "National Institutes of Health",
    "National Oceanic and Atmospheric Administration",
    "U.S. Army",
    "U.S. Navy",
    "U.S. Air Force",
    "U.S. Marine Corps",
    "U.S. Coast Guard",
    "U.S. Geological Survey",
    "U.S. Forest Service",
    "U.S. Fish and Wildlife Service",
    "U.S. Information Agency",
)
NASA_CAVEATS: Final = frozenset({Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT, Caveat.PUBLICITY_LIKENESS})
DOWNGRADE_CAVEATS: Final = frozenset({Caveat.THIRD_PARTY_CONTENT, Caveat.CONTRACTOR_MADE})
NASA_PARTNER_NOTE: Final = (
    "Credited to NASA together with a partner agency, contractor or other organisation; NASA's media guidelines "
    "generally allow reuse with credit, but the work may not be a US government work."
)
RS_NOC_US_NOTE: Final = "No copyright in the United States; status elsewhere may differ."

FIELDS: Final = "identifier,title,description,creator,date,year,licenseurl,possible-copyright-status,rights,collection,runtime,mediatype"
# The identifier tiebreak keeps the order stable across pages while download counts change.
SORT: Final = "downloads desc,identifier asc"
VIDEO_FORMATS: Final = frozenset(
    {"h.264", "h.264 HD", "MPEG4", "512Kb MPEG4", "HiRes MPEG4", "MPEG2", "Ogg Video", "Matroska", "QuickTime", "Cinepack", "WebM"}
)
# Image files that are not renditions: the item tile and the tiny "JPEG Thumb" derivative.
NON_RENDITION_IMAGE_FORMATS: Final = frozenset({"Item Tile", "JPEG Thumb"})
DESCRIPTION_MAX: Final = 500
UNTRUSTED_REASON: Final = "not in an allowlisted Internet Archive collection"
UNTRUSTED_IMAGE_REASON: Final = "not in an allowlisted Internet Archive image collection"
_NATIVE_TYPES: Final = {"movies": MediaType.VIDEO, "image": MediaType.IMAGE}

_LUCENE_SPECIAL: Final = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')
_BOOLEAN_WORD: Final = re.compile(r"\b(AND|OR|NOT)\b")
_COLLECTION_FILTERS: Final = {
    MediaType.VIDEO: "mediatype:movies AND collection:(" + " OR ".join(TRUSTED_COLLECTIONS) + ")",
    MediaType.IMAGE: "mediatype:image AND collection:(" + " OR ".join(TRUSTED_IMAGE_COLLECTIONS) + ")",
}
_CLOCK: Final = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")
_FEET_INCHES: Final = re.compile(r"""^(?:(\d+)\s*h\s*)?(\d+)\s*'\s*(\d+)\s*"?$""")
_SECONDS: Final = re.compile(r"^\d+(?:\.\d+)?$")
_RS_URL: Final = re.compile(r"rightsstatements\.org/vocab/([A-Za-z-]+)/", re.IGNORECASE)
_PUBLIC_DOMAIN_TEXT: Final = re.compile(r"^\s*public domain\.?\s*$", re.IGNORECASE)
_NASA_WORD: Final = re.compile(r"\bNASA\b")
# After a federal agency name, these introduce a second party rather than a sub-unit of the agency.
_MULTI_PARTY: Final = re.compile(r"[,;&+]|\b(?:and|with|by|for)\b", re.IGNORECASE)
_BASIS_BY_ID: Final = {"CC0-1.0": RightsBasis.CC0, licenses.PD_MARK: RightsBasis.PD_MARK, "CC-PDDC": RightsBasis.PD_UNSPECIFIED}


def escape_query(text: str) -> str:
    """Make user text a plain term query: Lucene operators are escaped and bare boolean words lowercased."""
    escaped = _LUCENE_SPECIAL.sub(r"\\\1", " ".join(text.split()))
    return _BOOLEAN_WORD.sub(lambda m: m.group(1).lower(), escaped)


def parse_runtime(value: str | None) -> float | None:
    """Parse ``M:SS``, ``H:MM:SS``, ``1h 21' 03"``, ``21' 49"`` or plain seconds; anything else is unknown."""
    if not value:
        return None
    text = value.strip()
    if _SECONDS.match(text):
        return float(text)
    match = _CLOCK.match(text) or _FEET_INCHES.match(text)
    if match is None:
        return None
    hours, minutes, seconds = (int(part) if part else 0 for part in match.groups())
    if seconds > 59:
        return None
    return float(hours * 3600 + minutes * 60 + seconds)


def is_federal_creator(creator: str) -> bool:
    """One creator string that names only a US federal body (a sub-unit such as ``NASA/Johnson Space Center`` is fine).

    A credit that also names another party ("NASA, Lockheed Martin", "U.S. Army and Walt Disney") is not federal.
    """
    text = creator.strip()
    if licenses.credit_caveats([text]):
        return False
    if any(pattern.match(text) for pattern in US_GOV_CREATOR_PATTERNS):
        return True
    for agency in FEDERAL_AGENCIES:
        if text == agency:
            return True
        if text.startswith(agency) and not text[len(agency)].isalnum():
            return _MULTI_PARTY.search(text[len(agency) :]) is None
    return False


class _IaDoc(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    identifier: str
    title: str | list[str] | None = None
    description: str | list[str] | None = None
    creator: str | list[str] | None = None
    date: str | None = None
    year: int | str | None = None
    licenseurl: str | None = None
    possible_copyright_status: str | None = Field(default=None, alias="possible-copyright-status")
    rights: str | list[str] | None = None
    collection: str | list[str] = []
    runtime: str | None = None
    mediatype: str | None = None


class _IaFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    format: str | None = None
    source: str | None = None
    size: str | int | None = None
    width: str | int | None = None
    height: str | int | None = None
    length: str | float | None = None
    md5: str | None = None


class _IaMetadata(BaseModel):
    model_config = ConfigDict(extra="ignore")

    metadata: _IaDoc
    files: list[_IaFile] = []


@dataclass(frozen=True)
class _Claim:
    license_id: str
    basis: RightsBasis
    confidence: Confidence
    version: str | None = None
    url: str | None = None
    jurisdiction_note: str | None = None


@dataclass(frozen=True)
class _Item:
    details: ClipDetails
    originals: frozenset[str]


def _as_list(value: str | list[str] | None) -> list[str]:
    if value is None:
        return []
    return [value] if isinstance(value, str) else value


def _as_int(value: str | int | None) -> int | None:
    if isinstance(value, int):
        return value
    if value is not None and value.strip().isdigit():
        return int(value)
    return None


def _has_no_error(body: JsonValue) -> bool:
    # A deep-paging error is a final answer rather than a transient failure, so it is accepted and handled by the caller.
    return not (isinstance(body, dict) and "error" in body and not _is_deep_paging(body))


def _is_deep_paging(body: JsonValue | None) -> bool:
    return isinstance(body, dict) and "DEEP_PAGING" in str(body.get("error"))


def _is_restrictive(doc: _IaDoc, claim: _Claim | None) -> bool:
    """The item's own fields say it is not freely usable: an NC/ND licence, an in-copyright or not-evaluated rights
    statement (anything but NoC-US), or a copyright notice in the rights text. Such a statement always wins over
    government signals inferred from the collection, identifier or creator."""
    if claim is not None and licenses.is_restrictive(claim.license_id, claim.basis):
        return True
    statement = _RS_URL.search(doc.possible_copyright_status or "")
    if statement is not None and statement.group(1).upper() != "NOC-US":
        return True
    return any(licenses.has_copyright_notice(licenses.strip_html(text)) for text in _as_list(doc.rights))


def _claim_from_fields(doc: _IaDoc) -> _Claim | None:
    """The item's own rights fields, in order: licenseurl, possible-copyright-status, a bare "Public Domain" rights text."""
    if doc.licenseurl:
        mapped = licenses.from_cc_url(doc.licenseurl)
        if mapped is not None:
            license_id, version = mapped
            basis = _BASIS_BY_ID.get(license_id, RightsBasis.CC_LICENSE)
            # Ported CC licenses keep their own URL; public-domain tools get the canonical one (IA has malformed variants).
            url = doc.licenseurl if basis is RightsBasis.CC_LICENSE else None
            return _Claim(license_id, basis, Confidence.UPLOADER_ASSERTED, version=version, url=url)
    status = (doc.possible_copyright_status or "").strip()
    if status == "NOT_IN_COPYRIGHT":
        return _Claim(licenses.PD_UNSPECIFIED, RightsBasis.PD_UNSPECIFIED, Confidence.UPLOADER_ASSERTED)
    statement = _RS_URL.search(status)
    if statement is not None:
        if statement.group(1).upper() == "NOC-US":
            return _Claim(licenses.RS_NOC_US, RightsBasis.RIGHTSSTATEMENTS, Confidence.UPLOADER_ASSERTED, jurisdiction_note=RS_NOC_US_NOTE)
        return None  # in copyright, undetermined or not evaluated: unknown, whatever the free-text rights say
    if any(_PUBLIC_DOMAIN_TEXT.match(licenses.strip_html(text)) for text in _as_list(doc.rights)):
        return _Claim(licenses.PD_UNSPECIFIED, RightsBasis.PD_UNSPECIFIED, Confidence.UPLOADER_ASSERTED)
    return None


def _us_gov(confidence: Confidence) -> _Claim:
    return _Claim(licenses.US_GOV_PD, RightsBasis.US_GOV_WORK, confidence, jurisdiction_note=licenses.US_GOV_NOTE)


def _collections(doc: _IaDoc) -> set[str]:
    # Favourite lists ("fav-<user>") are user bookmarks, not curated collections.
    return {c for c in _as_list(doc.collection) if not c.startswith("fav-")}


def _creators(doc: _IaDoc) -> list[str]:
    return [c.strip() for c in _as_list(doc.creator) if c.strip() and "@" not in c]


def _page_url(identifier: str) -> str:
    return f"https://archive.org/details/{identifier}"


def _trusted(media_type: MediaType) -> frozenset[str]:
    return frozenset(TRUSTED_IMAGE_COLLECTIONS if media_type is MediaType.IMAGE else TRUSTED_COLLECTIONS)


class InternetArchiveProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="internet_archive",
        name="Internet Archive",
        homepage="https://archive.org",
        terms_url="https://archive.org/about/terms.php",
        license_summary=(
            "Selected film collections (Prelinger, FedFlix, US government films, NASA) and NASA photos; rights are as asserted by uploaders"
        ),
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=100,
        max_offset=10_000,
        max_concurrency=2,
        min_interval_s=0.5,
        timeout_s=None,
        download_host_suffixes=("archive.org",),
        clip_id_pattern=r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}",
        media_types=frozenset({MediaType.VIDEO, MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    # --- mapping -------------------------------------------------------------------------------------------------

    def _license(self, doc: _IaDoc, title: str, creator: str | None, media_type: MediaType = MediaType.VIDEO) -> License:
        parts = AttributionParts(title=title, author=creator, source_name=self.info.name, page_url=_page_url(doc.identifier))
        statement = " / ".join([*_as_list(doc.rights), *_as_list(doc.possible_copyright_status)]) or None
        collections = _collections(doc)
        if not collections & _trusted(media_type):
            return licenses.unknown_license(parts, source_statement=statement)
        caveats: set[Caveat] = set()
        if "prelinger" in collections:
            caveats.add(Caveat.MUSIC_RIGHTS)  # soundtracks are the known risk in Prelinger films, whatever the licence
        claim = _claim_from_fields(doc)
        restrictive = _is_restrictive(doc, claim)
        creators = _creators(doc)
        gov: _Claim | None = None
        if collections & GOV_COLLECTIONS:
            # Positive government signals only: these collections also hold state, university and commercial films.
            if doc.identifier.startswith(THIRD_PARTY_ID_PREFIXES):
                caveats.add(Caveat.THIRD_PARTY_CONTENT)
            elif doc.identifier.startswith(GOV_ID_PREFIXES):
                gov = _us_gov(Confidence.COLLECTION_DEFAULT)  # outranks a permissive uploader claim, never a restrictive one
                caveats |= licenses.credit_caveats(creators)
            elif creators and all(is_federal_creator(c) for c in creators):
                gov = _us_gov(Confidence.INFERRED)
            else:
                caveats.add(Caveat.THIRD_PARTY_CONTENT)
        elif "nasa" in collections and any(_NASA_WORD.search(c) for c in creators):
            caveats |= NASA_CAVEATS
            if all(_NASA_WORD.search(c) or is_federal_creator(c) for c in creators):
                caveats |= licenses.credit_caveats(creators)
                gov = _us_gov(Confidence.COLLECTION_DEFAULT)
                if caveats & DOWNGRADE_CAVEATS:
                    # Partner or contractor credit: NASA's media guidelines, as in the NASA provider.
                    gov = _Claim(
                        licenses.NASA_MEDIA_GUIDELINES,
                        RightsBasis.AGENCY_POLICY,
                        Confidence.COLLECTION_DEFAULT,
                        jurisdiction_note=NASA_PARTNER_NOTE,
                    )
            else:
                caveats.add(Caveat.THIRD_PARTY_CONTENT)  # NASA next to a party that is not a government body
        if gov is not None and not restrictive:
            claim = gov
        if claim is None:
            return licenses.unknown_license(parts, source_statement=statement, caveats=caveats)
        return licenses.build_license(
            license_id=claim.license_id,
            basis=claim.basis,
            confidence=claim.confidence,
            parts=parts,
            url=claim.url,
            version=claim.version,
            caveats=caveats,
            jurisdiction_note=claim.jurisdiction_note,
            source_statement=statement,
        )

    @staticmethod
    def _media_type(doc: _IaDoc, lane: MediaType | None) -> tuple[MediaType, str | None]:
        """The clip's media type and, for a record of another type than the lane (or neither type), the reason."""
        native = (doc.mediatype or "").strip()
        found = _NATIVE_TYPES.get(native) if native else (lane or MediaType.VIDEO)
        if lane is not None:
            if found is lane:
                return lane, None
            return lane, f"not {'a video' if lane is MediaType.VIDEO else 'an image'} ({native})"
        if found is None:
            return MediaType.VIDEO, f"not a video or image ({native})"
        return found, None

    def _clip(
        self,
        doc: _IaDoc,
        *,
        lane: MediaType | None = None,
        duration_s: float | None = None,
        width: int | None = None,
        height: int | None = None,
    ) -> Clip:
        """Map one record. ``lane`` is the media type searched for; without it (details) the record's ``mediatype`` decides."""
        media_type, wrong_type = self._media_type(doc, lane)
        titles = [t.strip() for t in _as_list(doc.title) if t.strip()]
        title = titles[0] if titles else doc.identifier
        creator = "; ".join(_creators(doc)) or None
        description = licenses.strip_html(" ".join(_as_list(doc.description)), max_len=DESCRIPTION_MAX) or None
        date = doc.date[:10] if doc.date else (str(doc.year) if doc.year is not None else None)
        trusted = bool(_collections(doc) & _trusted(media_type))
        untrusted = UNTRUSTED_IMAGE_REASON if media_type is MediaType.IMAGE else UNTRUSTED_REASON
        is_video = media_type is MediaType.VIDEO
        return Clip(
            source=self.info.id,
            clip_id=doc.identifier,
            media_type=media_type,
            unusable_reason=wrong_type or (None if trusted else untrusted),
            title=title,
            description=description,
            duration_s=(duration_s if duration_s is not None else parse_runtime(doc.runtime)) if is_video else None,
            width=width,
            height=height,
            thumbnail_url=f"https://archive.org/services/img/{doc.identifier}",
            page_url=_page_url(doc.identifier),
            creator=creator,
            date=date,
            license=self._license(doc, title, creator, media_type),
        )

    def _valid_id(self, identifier: str) -> bool:
        try:
            validate_clip_id(self.info, identifier)
        except OpenFootageError:
            return False
        return True

    # --- search --------------------------------------------------------------------------------------------------

    @staticmethod
    def _query(text: str, media_type: MediaType = MediaType.VIDEO) -> str:
        collection_filter = _COLLECTION_FILTERS[media_type]
        escaped = escape_query(text)
        if not escaped:
            return collection_filter
        words = escaped.split()
        if len(words) == 1:
            return f"({escaped}) AND {collection_filter}"
        # Results are sorted by downloads (relevance order is not stable across pages), so a multi-word query also
        # needs one of its words in the title; otherwise popular films that mention the words in passing rank first.
        return f"title:({' OR '.join(words)}) AND ({escaped}) AND {collection_filter}"

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    async def _fetch_page(self, request: ProviderSearch, page: int, rows: int) -> ProviderPage:
        params: dict[str, str | int] = {
            "q": self._query(request.query, request.media_type),
            "fl[]": FIELDS,
            "sort[]": SORT,
            "rows": rows,
            "page": page,
            "output": "json",
        }
        try:
            body = await self._http.get_json(
                self.info.id, self._politeness, SEARCH_URL, params=params, deadline=request.deadline, accept=_has_no_error, error_body=True
            )
        except HttpStatusError as exc:
            if exc.status == 507 or _is_deep_paging(exc.body):
                return self._deep_paging_page()
            raise
        if _is_deep_paging(body):
            return self._deep_paging_page()
        response = body.get("response") if isinstance(body, dict) else None
        docs = response.get("docs") if isinstance(response, dict) else None
        if not isinstance(response, dict) or not isinstance(docs, list):
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected search response shape")
        clips: list[Clip] = []
        for position, raw in enumerate(docs):
            try:
                doc = _IaDoc.model_validate(raw)
            except ValidationError:
                clips.append(unusable_clip(self.info, position, "unparseable record"))
                continue
            valid = self._valid_id(doc.identifier)
            clips.append(self._clip(doc, lane=request.media_type) if valid else unusable_clip(self.info, position, "unsafe identifier"))
        found = response.get("numFound")
        total = found if isinstance(found, int) else None
        exhausted = len(docs) < rows or (total is not None and (page - 1) * rows + len(docs) >= total)
        return ProviderPage(clips=tuple(clips), native_count=len(docs), exhausted=exhausted, total=total)

    async def search(self, request: ProviderSearch) -> ProviderPage:
        return await fetch_page_window(request.offset, request.size, lambda page, rows: self._fetch_page(request, page, rows))

    # --- details and downloads -----------------------------------------------------------------------------------

    @staticmethod
    def _is_image_file(file: _IaFile) -> bool:
        container = file.name.rsplit(".", 1)[-1].lower() if "." in file.name else ""
        return container in IMAGE_CONTAINERS and file.format not in NON_RENDITION_IMAGE_FORMATS and ".thumbs/" not in file.name

    @classmethod
    def _renditions(
        cls, identifier: str, files: Sequence[_IaFile], media_type: MediaType = MediaType.VIDEO
    ) -> tuple[list[Rendition], frozenset[str], dict[str, float]]:
        renditions: list[Rendition] = []
        originals: set[str] = set()
        lengths: dict[str, float] = {}
        for file in files:
            if media_type is MediaType.IMAGE:
                if not cls._is_image_file(file):
                    continue
            elif file.format not in VIDEO_FORMATS or ".thumbs/" in file.name:
                continue
            renditions.append(
                Rendition(
                    id=file.name,
                    url=f"{DOWNLOAD_URL}/{identifier}/{quote(file.name)}",
                    container=file.name.rsplit(".", 1)[-1].lower(),
                    width=_as_int(file.width),
                    height=_as_int(file.height),
                    bytes=_as_int(file.size),
                    checksum=f"md5:{file.md5}" if file.md5 else None,
                )
            )
            if file.source == "original":
                originals.add(file.name)
            length = parse_runtime(str(file.length)) if file.length is not None else None
            if length is not None:
                lengths[file.name] = length
        return renditions, frozenset(originals), lengths

    async def _item(self, clip_id: str) -> _Item:
        clip_id = validate_clip_id(self.info, clip_id)
        body = await self._http.get_json(self.info.id, self._politeness, f"{METADATA_URL}/{clip_id}", accept=_has_no_error)
        if body == {}:  # the metadata API answers an unknown identifier with an empty object
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        try:
            item = _IaMetadata.model_validate(body)
        except ValidationError:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected metadata shape") from None
        media_type, wrong_type = self._media_type(item.metadata, None)
        renditions, originals, lengths = self._renditions(clip_id, item.files, media_type) if wrong_type is None else ([], frozenset(), {})
        largest = max(renditions, key=lambda r: r.bytes or 0, default=None)
        clip = self._clip(
            item.metadata,
            duration_s=lengths.get(largest.id) if largest else None,
            width=largest.width if largest else None,
            height=largest.height if largest else None,
        )
        return _Item(ClipDetails(clip=clip, renditions=tuple(renditions)), originals)

    async def details(self, clip_id: str) -> ClipDetails:
        return (await self._item(clip_id)).details

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        item = await self._item(clip_id)
        renditions = item.details.renditions
        if item.details.clip.media_type is MediaType.IMAGE:
            # Largest web-renderable file (by bytes: IA lists no image dimensions); TIFF only by name or as a last resort.
            image = pick_rendition(renditions, rendition, source=self.info.id, media_type=MediaType.IMAGE)
            return DownloadTarget(url=image.url, rendition=image, suggested_ext=image.container)
        if rendition == "best":
            originals = [r for r in renditions if r.id in item.originals]
            chosen = max(originals or renditions, key=lambda r: (r.height or 0, r.bytes or 0), default=None)
            if chosen is None:
                raise ProviderError(ErrorCode.RENDITION_NOT_FOUND, source=self.info.id, rendition=rendition)
        else:
            # Explicit item + file addressing: only a video file listed in this item's metadata can be downloaded.
            chosen = pick_rendition(renditions, rendition, source=self.info.id)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = InternetArchiveProvider
