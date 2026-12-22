"""DVIDS provider (Defense Visual Information Distribution Service, ``api.dvidshub.net``).

DVIDS hosts US military and other federal video with direct MP4 files, and still photographs. Two lanes:
``type=video`` (clip id = the numeric asset id, unchanged since v0.2) and ``type=image`` (clip id ``image-<n>``, so ids
never collide across types; ``details`` infers the asset type from the id). The API publishes no licence field, so every
clip carries an *inferred* US-government-work licence, downgraded by third-party evidence (non-government credits,
"courtesy of" segments) and replaced by "unknown" whenever a copyright notice appears.
"""

import math
import re
from collections.abc import Iterable, Sequence
from typing import ClassVar, Final

import httpx
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, ProviderError, SourceWarning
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
    ServerFilter,
    fetch_page_window,
    pick_rendition,
    unusable_clip,
    validate_clip_id,
)

API: Final = "https://api.dvidshub.net"
PAGE_URL: Final = "https://www.dvidshub.net/video/"
IMAGE_PAGE_URL: Final = "https://www.dvidshub.net/image/"
IMAGE_PREFIX: Final = "image-"
SITE_HOST: Final = "www.dvidshub.net"
SOURCE_NAME: Final = "DVIDS"
# Documented: if page * max_results exceeds 1000, DVIDS silently answers the *last valid page* instead of an error.
DEEP_PAGING_CAP: Final = 1000
THUMB_WIDTH: Final = 640
SHORT_DESCRIPTION_LENGTH: Final = 300  # documented maximum; more text to find credits and copyright notices in
DESCRIPTION_MAX: Final = 500
COURTESY_AUTHOR_MAX: Final = 80
HD_MIN_HEIGHT: Final = 720  # DVIDS "hd": at least 1280x720 and 6000 kbps
DOW_STATEMENT: Final = "The appearance of U.S. Department of War (DoW) visual information does not imply or constitute DoW endorsement."

_ASSET_ID_RE: Final = re.compile(r"(video|image):([1-9][0-9]{0,10})")
_LANE_TYPE: Final = {MediaType.VIDEO: "video", MediaType.IMAGE: "image"}
_IMAGE_EXTENSIONS: Final = {"jpg": "jpg", "jpeg": "jpg", "png": "png", "gif": "gif", "webp": "webp", "tif": "tif", "tiff": "tif"}
_BASE_CAVEATS: Final = frozenset({Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT, Caveat.PUBLICITY_LIKENESS})
# "courtesy (of) X" up to a sentence end: a period not preceded by a capital (so "U.S. Navy" stays whole) or a newline.
# Case-sensitive on purpose: under IGNORECASE the lookbehind [A-Z] would match every letter.
_COURTESY_RE: Final = re.compile(r"(?i:\bcourtesy\b)(?:\s+(?i:of))?\s*:?\s*(.*?)(?:(?<![A-Z])\.(?=\s|$)|\n|$)")
_TOKEN_SPLIT_RE: Final = re.compile(r"\s*(?:/|,|;|&|\band\b)\s*", re.IGNORECASE)
_GOV_RE: Final = re.compile(
    r"\bU\.\s?S\b|\bUS\b|\bUnited States\b|\bArmy\b|\bNavy\b|\bAir Force\b|\bMarines?\b|\bMarine Corps\b|\bCoast Guard\b"
    r"|\bSpace Force\b|\bNational Guard\b|\bDepartment of\b|\bDoD\b|\bDoW\b|\bNASA\b|\bDVIDS\b|\bDefense\b|\bFederal\b"
    r"|\bDivision\b|\bBrigade\b|\bBattalion\b|\bRegiment\b|\bSquadron\b|\bWing\b|\bFleet\b|\bCommand\b|\bPublic Affairs\b"
    r"|\bCombat Camera\b|\bGuardians?\b|\bSoldiers?\b|\bSailors?\b|\bAirmen\b|\bAirman\b|\bUSS\b|\bUSNS\b|\bUSCGC\b",
    re.IGNORECASE,
)
# Company and institution markers make a token third-party even when it also names a branch ("Army Films, Inc.").
_NON_GOV_RE: Final = re.compile(
    r"\b(?:Inc|LLC|Ltd|Corp|Corporation|Company|Co|GmbH|Productions?|Films?|Studios?|Records|Pictures|Entertainment"
    r"|Foundation|University|College|Museum|Network|News|TV|Broadcasting)\b",
    re.IGNORECASE,
)
# Allied and partner militaries also publish on DVIDS (multinational exercises, NATO commands). Their units share the
# branch words above ("Royal Australian Navy", "Japan Ground Self-Defense Force"), but their footage is not a US
# government work, so a foreign or multinational marker makes a credit or unit third-party.
_FOREIGN_RE: Final = re.compile(
    r"\b(?:Royal|His Majesty'?s|Her Majesty'?s|HMS|HMAS|HMCS|HMNZS|British|UK|Australian?|Canadian|Canada|New Zealand"
    r"|Japan(?:ese)?|JGSDF|JMSDF|JASDF|Self-Defen[cs]e|(?:South )?Korean?|ROK|Republic of|Philippines?|Philippine|Thai"
    r"|Indonesian|Malaysian|Singapore|Taiwan(?:ese)?|Indian|Pakistani|German|Bundeswehr|French|Italian|Spanish|Polish"
    r"|Dutch|Netherlands|Belgian|Norwegian|Danish|Swedish|Finnish|Estonian|Latvian|Lithuanian|Romanian|Bulgarian"
    r"|Hungarian|Czech|Slovak|Slovenian|Croatian|Albanian|Greek|Hellenic|Turkish|Ukrainian|Georgian|Israeli|Jordanian"
    r"|Saudi|Emirati|UAE|Qatari|Kuwaiti|Bahraini|Omani|Egyptian|Moroccan|Tunisian|Kenyan|Nigerian|Ghanaian|Mexican"
    r"|Brazilian|Chilean|Colombian|Peruvian|Argentine|Mongolian|Vietnamese|Iraqi|Afghan|NATO|Allied|Multinational"
    r"|Coalition|Ministry|Armed Forces of|Bundes\w*|Armée|Marine Nationale)\b",
    re.IGNORECASE,
)
_US_PREFIX_RE: Final = re.compile(r"(?:(?i:the)\s+)?(?:U\.\s?S\.?|US[A-Z]{0,3}|United States)\b")
_COPYRIGHT_POS_RE: Final = re.compile(r"©|\(c\)\s*\d{4}|\bcopyright", re.IGNORECASE)
_CONTAINERS: Final = {"video/mp4": "mp4", "video/quicktime": "mov", "video/x-m4v": "m4v", "video/webm": "webm"}
_EXTENSIONS: Final = frozenset({"mp4", "mov", "m4v", "webm"})


class _DvidsCredit(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str | None = None
    rank: str | None = None


class _DvidsThumb(BaseModel):
    model_config = ConfigDict(extra="ignore")

    url: str | None = None


class _DvidsFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    src: str | None = None
    type: str | None = None
    width: int | None = None
    height: int | None = None
    size: int | None = None
    bitrate: int | None = None


class _DvidsDimensions(BaseModel):
    model_config = ConfigDict(extra="ignore")

    width: int | str | None = None
    height: int | str | None = None


def _pixels(value: int | str | None) -> int | None:
    text = str(value).strip() if value is not None else ""
    return int(text) if text.isdigit() and int(text) > 0 else None


class _DvidsItem(BaseModel):
    """A search result or an asset; search sends ``credit`` as a string and ``thumbnail`` as a URL, the asset as objects."""

    model_config = ConfigDict(extra="ignore")

    id: str
    type: str | None = None
    title: str | None = None
    short_description: str | None = None
    description: str | None = None
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    thumbnail: str | _DvidsThumb | None = None
    url: str | None = None
    date: str | None = None
    credit: str | list[_DvidsCredit] | None = None
    unit_name: str | None = None
    files: list[JsonValue] = []
    image: str | None = None  # type=image: the full-resolution file
    dimensions: _DvidsDimensions | None = None  # type=image, asset only: original width/height (strings)


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    text = " ".join(value.split())
    return text or None


def courtesy_segments(text: str | None) -> list[str]:
    """Every ``courtesy (of) ...`` segment of a text, e.g. ``Footage courtesy of Lockheed Martin.``."""
    if not text:
        return []
    return [segment for match in _COURTESY_RE.findall(text) if (segment := _clean(match.strip(" :")))]


def is_government_credit(token: str) -> bool:
    """A credit token that names a US government body or service member, and no company or institution."""
    return _GOV_RE.search(token) is not None and _NON_GOV_RE.search(token) is None and not is_foreign_credit(token)


def is_foreign_credit(text: str | None) -> bool:
    """A credit or unit naming an allied, foreign or multinational body (never a US government work). A name that
    starts with a US marker ("U.S. Forces Japan", "USS Ronald Reagan") is a US unit stationed abroad."""
    name = (text or "").strip()
    return bool(name) and _US_PREFIX_RE.match(name) is None and _FOREIGN_RE.search(name) is not None


def _third_party_courtesy(segments: Iterable[str]) -> str | None:
    """The first courtesy segment with a token that is not recognisably the US government (restrictive evidence wins)."""
    for segment in segments:
        for token in _TOKEN_SPLIT_RE.split(segment):
            token = re.sub(r"^the\s+", "", token.strip(" ."), flags=re.IGNORECASE)
            if token and not is_government_credit(token):
                return segment
    return None


def _copyright_excerpt(text: str) -> str:
    match = _COPYRIGHT_POS_RE.search(text)
    start = match.start() if match is not None else 0
    excerpt = text[max(0, start - 80) : start + 160].strip()
    return f"Copyright notice in the DVIDS record: {excerpt}"


def _https(url: str) -> str:
    url = url.strip()
    return "https://" + url.removeprefix("http://") if url.startswith("http://") else url


def _container(file: _DvidsFile, url: str) -> str | None:
    mime = (file.type or "").split(";")[0].strip().lower()
    if mime in _CONTAINERS:
        return _CONTAINERS[mime]
    if mime and not mime.startswith("video/"):
        return None
    extension = httpx.URL(url).path.rsplit(".", 1)[-1].lower()
    return extension if extension in _EXTENSIONS else None


def _no_errors(body: JsonValue) -> bool:
    return isinstance(body, dict) and "errors" not in body


def _is_search(body: JsonValue) -> bool:
    return _no_errors(body) and isinstance(body, dict) and isinstance(body.get("results"), list)


def _is_asset(body: JsonValue) -> bool:
    return _no_errors(body) and isinstance(body, dict) and isinstance(body.get("results"), dict)


def _mentions_api_key(body: JsonValue) -> bool:
    errors = body.get("errors") if isinstance(body, dict) else None
    messages = errors if isinstance(errors, list) else [errors]
    return any(isinstance(m, str) and "api key" in m.lower() for m in messages)


class DvidsProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="dvids",
        name="DVIDS (Defense Visual Information Distribution Service)",
        homepage="https://www.dvidshub.net",
        terms_url="https://api.dvidshub.net/docs/tos",
        license_summary=(
            "US military and federal video, inferred public domain in the US as US government works; "
            "third-party credits or copyright notices downgrade it; insignia, endorsement and likeness restrictions apply"
        ),
        protocol_version=PROTOCOL_VERSION,
        requires_key="OPENFOOTAGE_DVIDS_API_KEY",
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=50,
        max_offset=DEEP_PAGING_CAP,
        server_side_filters=frozenset({ServerFilter.DURATION, ServerFilter.MIN_HEIGHT, ServerFilter.ORIENTATION}),
        max_concurrency=2,
        min_interval_s=0.5,
        timeout_s=None,
        download_host_suffixes=("d34w7g4gy10iej.cloudfront.net",),
        clip_id_pattern=r"(?:image-)?[1-9][0-9]{0,10}",
        media_types=frozenset({MediaType.VIDEO, MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)
        self._key = settings.api_key(self.info.requires_key or "")

    def __repr__(self) -> str:
        return f"{type(self).__name__}(id={self.info.id!r})"

    def _require_key(self) -> str:
        if self._key is None:
            raise ProviderError(ErrorCode.MISSING_API_KEY, source=self.info.id, env_var=self.info.requires_key or "")
        return self._key

    def _rejected(self) -> ProviderError:
        return ProviderError(ErrorCode.API_KEY_REJECTED, source=self.info.id, env_var=self.info.requires_key or "")

    # --- mapping -------------------------------------------------------------------------------------------------

    @staticmethod
    def _credit_names(item: _DvidsItem) -> list[str]:
        if isinstance(item.credit, str):
            return [name] if (name := _clean(item.credit)) else []
        names: list[str] = []
        for credit in item.credit or []:
            name = _clean(" ".join(part for part in (credit.rank, credit.name) if part))
            if name and _clean(credit.name):
                names.append(name)
        return names

    def _page_url(self, number: str, url: str | None, media_type: MediaType = MediaType.VIDEO) -> str:
        if url:
            parsed = httpx.URL(url.strip())
            if parsed.scheme == "https" and parsed.host == SITE_HOST:
                return str(parsed)
        return (IMAGE_PAGE_URL if media_type is MediaType.IMAGE else PAGE_URL) + number

    def _license(self, item: _DvidsItem, title: str, page_url: str, author: str, credits: Sequence[str]) -> License:
        texts = [licenses.strip_html(t) for t in (item.title, item.short_description, item.description) if t]
        courtesy = [segment for text in texts for segment in courtesy_segments(text)]
        caveats = set(_BASE_CAVEATS) | licenses.credit_caveats([*credits, item.unit_name, *courtesy])
        third_party = _third_party_courtesy(courtesy)
        foreign = [c for c in (*credits, item.unit_name) if c and is_foreign_credit(c)]
        if third_party is not None or foreign:
            caveats.add(Caveat.THIRD_PARTY_CONTENT)
        # Credit the party that triggered a downgrade (a flagged credit, else the courtesy segment), not the uploader.
        flagged = next((c for c in credits if licenses.credit_caveats([c]) or is_foreign_credit(c)), None)
        flagged = flagged or (_clean(item.unit_name) if item.unit_name in foreign else None)
        author = flagged or (third_party[:COURTESY_AUTHOR_MAX] if third_party else author)
        parts = AttributionParts(title=title, author=author, source_name=SOURCE_NAME, page_url=page_url)
        notice = next((text for text in texts if licenses.has_copyright_notice(text)), None)
        if notice is not None:
            # A copyright notice is restrictive evidence: never upgraded by the federal default.
            caveats.add(Caveat.THIRD_PARTY_CONTENT)
            return licenses.unknown_license(parts, source_statement=_copyright_excerpt(notice), caveats=caveats)
        # build_license turns US_GOV_PD with third-party or contractor caveats into GOV_HOSTED.
        return licenses.build_license(
            license_id=licenses.US_GOV_PD,
            basis=RightsBasis.US_GOV_WORK,
            confidence=Confidence.INFERRED,
            parts=parts,
            caveats=caveats,
            jurisdiction_note=licenses.US_GOV_NOTE,
            source_statement=DOW_STATEMENT,
        )

    def _clip(self, item: _DvidsItem, position: int, renditions: Sequence[Rendition] = (), lane: MediaType | None = None) -> Clip:
        """Map a search result or an asset. ``lane`` is the requested media type (search); by default the asset's own."""
        match = _ASSET_ID_RE.fullmatch(item.id)
        prefix = item.id.split(":", 1)[0]
        kind = (item.type or (match.group(1) if match else prefix)).lower()
        wanted = _LANE_TYPE[lane] if lane is not None else (match.group(1) if match else "video")
        if match is None or kind != wanted or match.group(1) != wanted:
            article = "an" if wanted == "image" else "a"
            return unusable_clip(self.info, position, f"not {article} {wanted} ({prefix if match is None else kind})")
        media_type = MediaType.IMAGE if wanted == "image" else MediaType.VIDEO
        number = match.group(2)
        title = _clean(item.title) or f"DVIDS {wanted} {number}"
        page_url = self._page_url(number, item.url, media_type)
        credits = self._credit_names(item)
        creator = credits[0] if credits else (_clean(item.unit_name) or SOURCE_NAME)
        thumbnail = item.thumbnail.url if isinstance(item.thumbnail, _DvidsThumb) else item.thumbnail
        largest = max(renditions, key=lambda r: (r.height or 0, r.width or 0), default=None)
        width, height = (largest.width, largest.height) if largest is not None else (item.width, item.height)
        if item.dimensions is not None and largest is None:
            width, height = _pixels(item.dimensions.width) or width, _pixels(item.dimensions.height) or height
        description = item.description or item.short_description
        is_video = media_type is MediaType.VIDEO
        return Clip(
            source=self.info.id,
            clip_id=number if is_video else IMAGE_PREFIX + number,
            media_type=media_type,
            title=title,
            description=licenses.strip_html(description, max_len=DESCRIPTION_MAX) or None if description else None,
            duration_s=item.duration if is_video and item.duration is not None and item.duration > 0 else None,
            width=width if width and width > 0 else None,
            height=height if height and height > 0 else None,
            thumbnail_url=thumbnail.strip() if thumbnail and thumbnail.strip().startswith("https://") else None,
            page_url=page_url,
            creator=creator,
            date=item.date[:10] if item.date else None,
            license=self._license(item, title, page_url, creator, credits),
        )

    def _parse_clip(self, raw: JsonValue, position: int, lane: MediaType) -> Clip:
        try:
            item = _DvidsItem.model_validate(raw)
        except ValidationError:
            return unusable_clip(self.info, position, "unusable record")
        return self._clip(item, position, lane=lane)

    # --- search --------------------------------------------------------------------------------------------------

    def _deep_paging_page(self) -> ProviderPage:
        warning = ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning()
        return ProviderPage(clips=(), native_count=0, exhausted=True, warnings=(warning,))

    def _search_params(self, request: ProviderSearch, page: int, page_size: int, key: str) -> dict[str, str | int]:
        params: dict[str, str | int] = {
            "api_key": key,
            "q": request.query,
            "type": _LANE_TYPE[request.media_type],
            "page": page,
            "max_results": page_size,
            "thumb_width": THUMB_WIDTH,
            "short_description_length": SHORT_DESCRIPTION_LENGTH,
        }
        filters = request.filters
        if filters.orientation is not None:
            params["aspect_ratio"] = filters.orientation  # documented values: landscape, portrait, square
        if request.media_type is not MediaType.VIDEO:
            return params  # hd and duration only apply to video
        if filters.min_height is not None and filters.min_height >= HD_MIN_HEIGHT:
            params["hd"] = 1
        if filters.min_duration_s is not None:
            params["from_duration"] = math.floor(filters.min_duration_s)
        if filters.max_duration_s is not None:
            params["to_duration"] = math.ceil(filters.max_duration_s)
        return params

    async def _fetch_page(self, request: ProviderSearch, page: int, page_size: int, key: str) -> ProviderPage:
        end = page * page_size
        if end > DEEP_PAGING_CAP:
            # Never ask: DVIDS would answer the last valid page again, silently repeating results.
            return self._deep_paging_page()
        try:
            body = await self._http.get_json(
                self.info.id,
                self._politeness,
                f"{API}/search",
                params=self._search_params(request, page, page_size, key),
                deadline=request.deadline,
                accept=_is_search,
                error_body=True,
            )
        except HttpStatusError as exc:
            if exc.status in (401, 403):
                raise self._rejected() from None
            raise
        raw_items = body.get("results") if isinstance(body, dict) else None
        if not isinstance(raw_items, list):  # pragma: no cover - guaranteed by _is_search
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected response shape")
        clips = tuple(self._parse_clip(raw, position, request.media_type) for position, raw in enumerate(raw_items))
        page_info = body.get("page_info") if isinstance(body, dict) else None
        total = page_info.get("total_results") if isinstance(page_info, dict) else None
        total = total if isinstance(total, int) and not isinstance(total, bool) else None
        full = len(raw_items) >= page_size
        at_cap = end >= DEEP_PAGING_CAP
        warnings: tuple[SourceWarning, ...] = ()
        if full and at_cap and (total is None or total >= DEEP_PAGING_CAP):
            warnings = (ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=self.info.id).to_warning(),)
        return ProviderPage(clips=clips, native_count=len(raw_items), exhausted=not full or at_cap, total=total, warnings=warnings)

    async def search(self, request: ProviderSearch) -> ProviderPage:
        key = self._require_key()

        async def fetch(page: int, page_size: int) -> ProviderPage:
            return await self._fetch_page(request, page, page_size, key)

        return await fetch_page_window(request.offset, min(request.size, self.info.max_page_size), fetch)

    # --- details -------------------------------------------------------------------------------------------------

    def _renditions(self, files: Sequence[JsonValue]) -> tuple[Rendition, ...]:
        found: dict[str, Rendition] = {}
        for index, raw in enumerate(files):
            try:
                file = _DvidsFile.model_validate(raw)
            except ValidationError:
                continue
            if not file.src:
                continue
            url = _https(file.src)
            container = _container(file, url)
            if container is None or not host_allowed(httpx.URL(url), self.info.download_host_suffixes):
                continue
            rendition_id = f"{file.height}p-{file.bitrate}" if file.height and file.bitrate else f"file-{index}"
            if rendition_id in found:
                continue
            found[rendition_id] = Rendition(
                id=rendition_id, url=url, container=container, width=file.width, height=file.height, bytes=file.size
            )
        return tuple(found.values())

    def _image_renditions(self, item: _DvidsItem) -> tuple[Rendition, ...]:
        """The one full-resolution file of an image asset (``image``), with its original ``dimensions``."""
        if not item.image:
            return ()
        url = _https(item.image)
        name = httpx.URL(url).path.rsplit("/", 1)[-1]
        container = _IMAGE_EXTENSIONS.get(name.rsplit(".", 1)[-1].lower()) if "." in name else None
        if container is None or not host_allowed(httpx.URL(url), self.info.download_host_suffixes):
            return ()
        dims = item.dimensions or _DvidsDimensions()
        return (Rendition(id="original", url=url, container=container, width=_pixels(dims.width), height=_pixels(dims.height)),)

    async def details(self, clip_id: str) -> ClipDetails:
        key = self._require_key()
        clip_id = validate_clip_id(self.info, clip_id)
        media_type = MediaType.IMAGE if clip_id.startswith(IMAGE_PREFIX) else MediaType.VIDEO
        asset_id = f"image:{clip_id.removeprefix(IMAGE_PREFIX)}" if media_type is MediaType.IMAGE else f"video:{clip_id}"
        params: dict[str, str | int] = {"api_key": key, "id": asset_id, "thumb_width": THUMB_WIDTH}
        try:
            body = await self._http.get_json(
                self.info.id, self._politeness, f"{API}/asset", params=params, accept=_is_asset, error_body=True
            )
        except HttpStatusError as exc:
            if exc.status == 401 or (exc.status == 403 and _mentions_api_key(exc.body)):
                raise self._rejected() from None
            if exc.status in (403, 404):
                # 403 without a key error: the asset is not (or no longer) published; DVIDS terms require purging it.
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            raise
        raw = body.get("results") if isinstance(body, dict) else None
        try:
            item = _DvidsItem.model_validate(raw)
        except ValidationError:
            item = None
        kind = _LANE_TYPE[media_type]
        if item is None or item.id != asset_id or (item.type or kind).lower() != kind:
            raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id)
        renditions = self._image_renditions(item) if media_type is MediaType.IMAGE else self._renditions(item.files)
        clip = self._clip(item, 0, renditions, lane=media_type)
        if media_type is MediaType.IMAGE and not renditions:
            clip = clip.model_copy(update={"unusable_reason": "no image file on an allowlisted host"})
        return ClipDetails(clip=clip, renditions=renditions)

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details = await self.details(clip_id)
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=details.clip.media_type)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = DvidsProvider
