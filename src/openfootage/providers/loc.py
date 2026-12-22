"""Library of Congress provider (``loc``), off by default.

Searches the loc.gov JSON API in two lanes: the ``film-and-videos`` format for video and ``photos`` (prints and
photographs, faceted to ``online-format:image``) for still images. Search results carry no rights field, so every
search hit has an unknown license; the item endpoint used by ``details`` adds the Library's rights text and the files.
See ``docs/sources/loc.md`` for terms, rate limits and the mapping rules.
"""

import re
from typing import ClassVar, Final
from urllib.parse import quote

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
    fetch_page_window,
    pick_rendition,
    unusable_clip,
    validate_clip_id,
)

SEARCH_URL: Final = "https://www.loc.gov/film-and-videos/"
IMAGE_SEARCH_URL: Final = "https://www.loc.gov/photos/"
IMAGE_FACET: Final = "online-format:image"
PHOTO_FORMAT: Final = "photo, print, drawing"
ITEM_URL: Final = "https://www.loc.gov/item/{clip_id}/"
MEDIA_HOSTS: Final = ("tile.loc.gov",)
NKR_NOTE: Final = "Assessed by the Library of Congress for the United States; status elsewhere may differ."

_ITEM_PATH_RE: Final = re.compile(r"^https?://www\.loc\.gov/item/([^/?#]+)/?$")
# A title or credit without a sentence break, so nothing can qualify the statement behind it.
_PLAIN: Final = r"(?:U\.S\.|[^.;:!?])+"
_LOC_URL: Final = r"https?://(?:www\.|guides\.)?loc\.gov/[\w./#-]*"
# The whole statement must be the determination. Live variants: "No known restrictions on publication.", "No known
# restrictions on use or reproduction." and "No known restrictions. For information, see <page title> <loc.gov URL>".
_NKR_RE: Final = re.compile(
    rf"no known restrictions(?: on (?:publication|use or reproduction))?(?:\.?|\. For information,? see:? {_PLAIN}(?:{_LOC_URL}|\.)?)",
    re.IGNORECASE,
)
# Paragraphs that may stand next to the determination: recorded boilerplate that adds no limit of its own.
_NEUTRAL_RIGHTS_RE: Final = re.compile(
    r"The contents of (?:the )?[^.;:!?]+ are in the public domain and are free to use and reuse\."
    rf"|Credit Line: {_PLAIN}\.?"
    r"|For information about reproducing, publishing, and citing material from this collection, as well as access to the "
    rf"original items, see: {_PLAIN}\.?"
    r"|More about Copyright and other Restrictions\.?"
    r"|For guidance about compiling full citations consult Citing Primary Sources\.?",
    re.IGNORECASE,
)
# Limits that could hide inside a page title or a credit line.
_LIMIT_RE: Final = re.compile(
    r"\b(?:restricted|copyright(?:ed)?|permission|not evaluated|reserved|except|only|may|must|some)\b|\u00a9|\(c\)", re.IGNORECASE
)
_COPYRIGHT_LINK_RE: Final = re.compile(r"More about Copyright and other Restrictions\.?", re.IGNORECASE)
_PARAGRAPH_END_RE: Final = re.compile(r"</p\s*>|</li\s*>|</div\s*>|<br\s*/?>", re.IGNORECASE)
_CREDIT_RE: Final = re.compile(r"Credit Line:\s*([^.]+)")
_CONTAINERS: Final = {"video/mp4": "mp4", "video/quicktime": "mov", "video/webm": "webm", "video/mpeg": "mpg"}
# JPEG 2000 masters are left out: browsers do not render them and the IIIF service serves the same image as JPEG.
_IMAGE_CONTAINERS: Final = {"image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png", "image/gif": "gif", "image/tiff": "tif"}
_SIZE_FRAGMENT_RE: Final = re.compile(r"#h=(\d+)&w=(\d+)$")
_IIIF_RE: Final = re.compile(r"^(https://tile\.loc\.gov/image-services/iiif/[^/?#]+)/(?:full/pct:([\d.]+)/0/default\.jpg|info\.json)$")
# IIIF scales offered for images: ``max`` is the full size.
_IIIF_SCALES: Final = (("max", 100), ("pct50", 50), ("pct25", 25))
_DESCRIPTION_MAX: Final = 500


class _Resource(BaseModel):
    model_config = ConfigDict(extra="ignore")

    download_restricted: bool | None = None
    duration: float | None = None
    files: JsonValue = None  # an int in search results, a list of lists of file records on the item endpoint


class _Result(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: str
    title: str | None = None
    date: str | None = None
    contributor: list[str] = []
    description: list[str] = []
    online_format: list[str] = []
    original_format: list[str] = []
    image_url: list[str] = []
    resources: list[_Resource] = []


class _Pagination(BaseModel):
    model_config = ConfigDict(extra="ignore")

    next: str | None = None
    of: int | None = None


class _SearchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    results: list[JsonValue]
    pagination: _Pagination


class _Item(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str | None = None
    date: str | None = None
    contributor_names: list[str] = []
    summary: list[str] = []
    rights: list[str] | str | None = None
    rights_advisory: list[str] | str | None = None
    image_url: list[str] = []
    online_format: list[str] = []
    original_format: list[str] = []


class _ItemBody(BaseModel):
    model_config = ConfigDict(extra="ignore")

    item: _Item
    resources: list[_Resource] = []


def _is_ok(body: JsonValue) -> bool:
    """loc.gov reports failures as ``{"status": 503, "exception": "..."}``; such a body is never cached."""
    if not isinstance(body, dict):
        return True
    status = body.get("status")
    return "exception" not in body and status in (None, 200)


def clip_id_from_url(url: str) -> str | None:
    """Return ``<id>`` from a ``www.loc.gov/item/<id>/`` URL, or ``None`` for any other URL."""
    match = _ITEM_PATH_RE.match(url.strip())
    if match is None or match.group(1) in (".", ".."):
        return None
    return match.group(1)


def _media_url(url: str | None) -> str | None:
    """The URL as HTTPS on an allowlisted media host (protocol-relative URLs are upgraded), else ``None``."""
    if not url:
        return None
    if url.startswith("//"):
        url = "https:" + url
    try:
        allowed = host_allowed(httpx.URL(url), MEDIA_HOSTS)
    except (httpx.InvalidURL, ValueError):  # ValueError covers IDNA errors from malformed host names
        return None
    return url if allowed else None


def _text(value: list[str] | str | None) -> str:
    if value is None:
        return ""
    return licenses.strip_html(" ".join(value) if isinstance(value, list) else value)


def _statements(value: list[str] | str | None) -> list[str]:
    """The paragraphs of a rights field as plain text; empty ones are dropped."""
    entries = [value] if isinstance(value, str) else value or []
    return [text for entry in entries for part in _PARAGRAPH_END_RE.split(entry) if (text := licenses.strip_html(part))]


def _is_determination(text: str) -> bool:
    return _NKR_RE.fullmatch(text) is not None and _LIMIT_RE.search(text) is None


def _is_neutral(text: str) -> bool:
    if _COPYRIGHT_LINK_RE.fullmatch(text):
        return True
    return _NEUTRAL_RIGHTS_RE.fullmatch(text) is not None and _LIMIT_RE.search(text) is None


def no_known_restrictions(advisory: list[str], rights: list[str]) -> bool:
    """Whether the item's whole rights text amounts to "no known restrictions".

    Every advisory must be the determination itself, and every rights paragraph must be the determination or recorded
    neutral boilerplate. One qualified, contradictory or unrecognised paragraph makes the licence unknown.
    """
    determined = any(_is_determination(text) for text in (*advisory, *rights))
    return determined and all(map(_is_determination, advisory)) and all(_is_determination(text) or _is_neutral(text) for text in rights)


def _single_duration(resources: list[_Resource]) -> float | None:
    # With several resources (reels, segments) one duration cannot describe the clip.
    return resources[0].duration if len(resources) == 1 else None


def _file_records(resource: _Resource) -> list[dict[str, JsonValue]]:
    if not isinstance(resource.files, list):
        return []
    return [entry for group in resource.files if isinstance(group, list) for entry in group if isinstance(entry, dict)]


def _rendition_id(url: str, taken: set[str]) -> str:
    name = url.rsplit("/", 1)[-1]
    stem, dot, ext = name.rpartition(".")
    candidate, counter = name, 2
    while candidate in taken:
        candidate = f"{stem}-{counter}{dot}{ext}"
        counter += 1
    return candidate


def _renditions(resources: list[_Resource]) -> tuple[tuple[Rendition, ...], bool]:
    """Video files of downloadable resources, and whether any resource is marked view-only."""
    renditions: list[Rendition] = []
    taken: set[str] = set()
    seen_urls: set[str] = set()
    view_only = False
    for resource in resources:
        if resource.download_restricted:
            view_only = True
            continue
        for record in _file_records(resource):
            mimetype, url = record.get("mimetype"), record.get("url")
            if not isinstance(mimetype, str) or not mimetype.startswith("video/") or not isinstance(url, str):
                continue
            if url in seen_urls or _media_url(url) != url:
                continue
            seen_urls.add(url)
            rendition_id = _rendition_id(url, taken)
            taken.add(rendition_id)
            size, width, height = record.get("size"), record.get("width"), record.get("height")
            renditions.append(
                Rendition(
                    id=rendition_id,
                    url=url,
                    container=_CONTAINERS.get(mimetype) or mimetype.removeprefix("video/"),
                    width=width if isinstance(width, int) else None,
                    height=height if isinstance(height, int) else None,
                    bytes=size if isinstance(size, int) else None,
                )
            )
    return tuple(renditions), view_only


def _int(value: JsonValue) -> int | None:
    """A positive pixel size from an int or a digit string (loc.gov uses both); 0 means unknown."""
    if isinstance(value, str) and value.isdigit():
        value = int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _largest_size(image_urls: list[str]) -> tuple[int | None, int | None]:
    """Width and height of the largest ``#h=<h>&w=<w>`` image URL (search results carry no other size)."""
    sizes = [(int(m[2]), int(m[1])) for m in (_SIZE_FRAGMENT_RE.search(u) for u in image_urls) if m]
    return max(sizes) if sizes else (None, None)


def _iiif_renditions(base: str, width: int, height: int) -> list[Rendition]:
    return [
        Rendition(
            id=rendition_id,
            url=f"{base}/full/pct:{pct}/0/default.jpg",
            container="jpg",
            width=max(1, round(width * pct / 100)),
            height=max(1, round(height * pct / 100)),
        )
        for rendition_id, pct in _IIIF_SCALES
    ]


def _image_renditions(resources: list[_Resource]) -> tuple[tuple[Rendition, ...], bool]:
    """Image files of downloadable resources, and whether any resource is marked view-only.

    Files served through the IIIF image service become ``max``/``pct50``/``pct25`` JPEGs (built from the service URL
    and the full size); other files (``storage-services`` JPEG/GIF derivatives, TIFF masters) keep their file name as
    id. Only the first resource that has images is used: one item, one picture.
    """
    view_only = False
    for resource in resources:
        if resource.download_restricted:
            view_only = True
            continue
        renditions: list[Rendition] = []
        taken: set[str] = set()
        iiif_base: str | None = None
        full: tuple[int, int] | None = None
        for record in _file_records(resource):
            mimetype, url = record.get("mimetype"), record.get("url")
            width, height = _int(record.get("width")), _int(record.get("height"))
            info = record.get("info")
            for candidate in (url, info):
                match = _IIIF_RE.match(candidate) if isinstance(candidate, str) else None
                if match is None:
                    continue
                iiif_base = iiif_base or match[1]
                if width and height and (match[2] is None or float(match[2]) == 100):
                    full = full or (width, height)  # the info.json master or the pct:100 file
            if not isinstance(url, str) or not isinstance(mimetype, str) or mimetype not in _IMAGE_CONTAINERS:
                continue
            if _IIIF_RE.match(url) or _media_url(url) != url:
                continue
            rendition_id = _rendition_id(url, taken)
            taken.add(rendition_id)
            size = record.get("size")
            renditions.append(
                Rendition(
                    id=rendition_id,
                    url=url,
                    container=_IMAGE_CONTAINERS[mimetype],
                    width=width,
                    height=height,
                    bytes=size if isinstance(size, int) and not isinstance(size, bool) else None,
                )
            )
        if iiif_base is not None and full is not None and _media_url(iiif_base + "/") is not None:
            renditions = _iiif_renditions(iiif_base, *full) + renditions
        if renditions:
            return tuple(renditions), view_only
    return (), view_only


def _item_media_type(item: _Item, resources: list[_Resource]) -> MediaType:
    """Video when the item has video files or a video online format; image for prints and photographs."""
    if any(
        isinstance(r.get("mimetype"), str) and str(r.get("mimetype")).startswith("video/") for res in resources for r in _file_records(res)
    ):
        return MediaType.VIDEO
    online = {f.lower() for f in item.online_format}
    original = {f.lower() for f in item.original_format}
    if "video" in online or "film, video" in original:
        return MediaType.VIDEO
    return MediaType.IMAGE if "image" in online or PHOTO_FORMAT in original else MediaType.VIDEO


class LocProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="loc",
        name="Library of Congress",
        homepage="https://www.loc.gov",
        terms_url="https://www.loc.gov/legal/",
        license_summary="Film and video collections; rights are stated per item and are unknown in search results",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=False,
        paging=Paging.PAGE,
        max_page_size=100,
        # Documented: paging past the 100,000th item of a result set is not supported.
        max_offset=100_000,
        max_concurrency=1,
        # Documented: 20 requests per minute for the JSON API, blocked for an hour when exceeded.
        min_interval_s=3.0,
        timeout_s=10.0,
        download_host_suffixes=MEDIA_HOSTS,
        clip_id_pattern=r"[a-z0-9][a-z0-9._-]{0,63}",
        media_types=frozenset({MediaType.VIDEO, MediaType.IMAGE}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    def _parts(self, title: str, creator: str | None, clip_id: str) -> AttributionParts:
        return AttributionParts(title=title, author=creator, source_name=self.info.name, page_url=ITEM_URL.format(clip_id=clip_id))

    def _clip(self, result: _Result, lane: MediaType) -> Clip | None:
        clip_id = clip_id_from_url(result.id)
        if clip_id is None or re.fullmatch(self.info.clip_id_pattern, clip_id) is None:
            return None
        title = (result.title or "").strip() or clip_id
        creator = result.contributor[0] if result.contributor else None
        formats = [f.lower() for f in result.online_format]
        wanted, kind = ("image", "an image") if lane is MediaType.IMAGE else ("video", "a video")
        unusable = None if wanted in formats else f"not {kind} ({', '.join(formats) or 'no online format'})"
        description = licenses.strip_html(result.description[0], max_len=_DESCRIPTION_MAX) if result.description else ""
        width, height = _largest_size(result.image_url) if lane is MediaType.IMAGE else (None, None)
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=lane,
            unusable_reason=unusable,
            title=title,
            description=description or None,
            duration_s=None if lane is MediaType.IMAGE else _single_duration(result.resources),
            width=width,
            height=height,
            thumbnail_url=_media_url(result.image_url[0] if result.image_url else None),
            page_url=ITEM_URL.format(clip_id=clip_id),
            creator=creator,
            date=result.date,
            # Search results have no rights field, and fetching every item would cost one request per hit.
            license=licenses.unknown_license(self._parts(title, creator, clip_id)),
        )

    async def _fetch_page(self, query: str, page: int, size: int, deadline: float, lane: MediaType) -> ProviderPage:
        params: dict[str, str | int] = {"q": query, "fo": "json", "c": size, "sp": page, "at": "results,pagination"}
        url = SEARCH_URL
        if lane is MediaType.IMAGE:
            url = IMAGE_SEARCH_URL
            params["fa"] = IMAGE_FACET  # without the facet, books and manuscripts appear among the photos
        body = await self._http.get_json(self.info.id, self._politeness, url, params=params, deadline=deadline, accept=_is_ok)
        try:
            parsed = _SearchBody.model_validate(body)
        except ValidationError:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected search response shape") from None
        clips: list[Clip] = []
        for position, raw in enumerate(parsed.results):
            try:
                clip = self._clip(_Result.model_validate(raw), lane)
            except ValidationError:
                clip = None
            # Records that are not items become unusable placeholders, so positions match native positions.
            clips.append(clip if clip is not None else unusable_clip(self.info, position, "not an item record"))
        return ProviderPage(
            clips=tuple(clips),
            native_count=len(parsed.results),
            exhausted=parsed.pagination.next is None,
            total=parsed.pagination.of,
        )

    async def search(self, request: ProviderSearch) -> ProviderPage:
        async def fetch(page: int, size: int) -> ProviderPage:
            return await self._fetch_page(request.query, page, size, request.deadline, request.media_type)

        return await fetch_page_window(request.offset, request.size, fetch)

    def _license(self, item: _Item, title: str, creator: str | None, clip_id: str) -> License:
        statement = _text(item.rights)
        # The Library asks for its credit line; it reads better than a catalogue name with a role suffix.
        credit = _CREDIT_RE.search(statement)
        parts = self._parts(title, credit.group(1).strip() if credit else creator, clip_id)
        advisory = _text(item.rights_advisory)
        # The advisory decides, so the evidence shows it first (unless the rights text already opens with it).
        if advisory and not statement.startswith(advisory):
            statement = f"{advisory} / {statement}" if statement else advisory
        if no_known_restrictions(_statements(item.rights_advisory), _statements(item.rights)):
            return licenses.build_license(
                license_id=licenses.NO_KNOWN_RESTRICTIONS,
                basis=RightsBasis.RIGHTSSTATEMENTS,
                confidence=Confidence.INFERRED,
                parts=parts,
                jurisdiction_note=NKR_NOTE,
                source_statement=statement or None,
            )
        return licenses.unknown_license(parts, source_statement=statement or None)

    async def _details(self, clip_id: str) -> tuple[ClipDetails, bool]:
        clip_id = validate_clip_id(self.info, clip_id)
        params: dict[str, str | int] = {"fo": "json", "at": "item,resources"}
        url = ITEM_URL.format(clip_id=quote(clip_id, safe=""))
        try:
            body = await self._http.get_json(self.info.id, self._politeness, url, params=params, accept=_is_ok)
        except HttpStatusError as exc:
            if exc.status == 404:
                raise ProviderError(ErrorCode.CLIP_NOT_FOUND, source=self.info.id, clip_id=clip_id) from None
            raise
        try:
            parsed = _ItemBody.model_validate(body)
        except ValidationError:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected item response shape") from None
        item = parsed.item
        title = (item.title or "").strip() or clip_id
        creator = item.contributor_names[0] if item.contributor_names else None
        media_type = _item_media_type(item, parsed.resources)
        if media_type is MediaType.IMAGE:
            renditions, view_only = _image_renditions(parsed.resources)
            width, height = max(((r.width or 0, r.height or 0) for r in renditions), default=(0, 0))
        else:
            renditions, view_only = _renditions(parsed.resources)
            width = height = 0
        description = licenses.strip_html(item.summary[0], max_len=_DESCRIPTION_MAX) if item.summary else ""
        clip = Clip(
            source=self.info.id,
            clip_id=clip_id,
            media_type=media_type,
            title=title,
            description=description or None,
            duration_s=None if media_type is MediaType.IMAGE else _single_duration(parsed.resources),
            width=width or None,
            height=height or None,
            thumbnail_url=_media_url(item.image_url[0] if item.image_url else None),
            page_url=ITEM_URL.format(clip_id=clip_id),
            creator=creator,
            date=item.date,
            license=self._license(item, title, creator, clip_id),
        )
        return ClipDetails(clip=clip, renditions=renditions), view_only

    async def details(self, clip_id: str) -> ClipDetails:
        details, _ = await self._details(clip_id)
        return details

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        details, view_only = await self._details(clip_id)
        if not details.renditions and view_only:
            # The error template has no detail slot, so the reason travels with the rendition name.
            raise ProviderError(ErrorCode.RENDITION_NOT_FOUND, source=self.info.id, rendition=f"{rendition} (view-only item)")
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id, media_type=details.clip.media_type)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = LocProvider
