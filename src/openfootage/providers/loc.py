"""Library of Congress provider (``loc``), off by default.

Searches the loc.gov JSON API ``film-and-videos`` format. Search results carry no rights field, so every search hit
has an unknown license; the item endpoint used by ``details`` adds the Library's rights text and the video files.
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
ITEM_URL: Final = "https://www.loc.gov/item/{clip_id}/"
MEDIA_HOSTS: Final = ("tile.loc.gov",)
NKR_NOTE: Final = "Assessed by the Library of Congress for the United States; status elsewhere may differ."

_ITEM_PATH_RE: Final = re.compile(r"^https?://www\.loc\.gov/item/([^/?#]+)/?$")
# Anchored: only a statement that *is* the determination counts, never collection prose that mentions the phrase.
_NKR_RE: Final = re.compile(r"\s*no known restrictions on publication\b", re.IGNORECASE)
_CREDIT_RE: Final = re.compile(r"Credit Line:\s*([^.]+)")
_CONTAINERS: Final = {"video/mp4": "mp4", "video/quicktime": "mov", "video/webm": "webm", "video/mpeg": "mpg"}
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
        media_types=frozenset({MediaType.VIDEO}),
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._politeness = self.info.politeness(settings)

    def _parts(self, title: str, creator: str | None, clip_id: str) -> AttributionParts:
        return AttributionParts(title=title, author=creator, source_name=self.info.name, page_url=ITEM_URL.format(clip_id=clip_id))

    def _clip(self, result: _Result) -> Clip | None:
        clip_id = clip_id_from_url(result.id)
        if clip_id is None or re.fullmatch(self.info.clip_id_pattern, clip_id) is None:
            return None
        title = (result.title or "").strip() or clip_id
        creator = result.contributor[0] if result.contributor else None
        formats = [f.lower() for f in result.online_format]
        unusable = None if "video" in formats else f"not a video ({', '.join(formats) or 'no online format'})"
        description = licenses.strip_html(result.description[0], max_len=_DESCRIPTION_MAX) if result.description else ""
        return Clip(
            source=self.info.id,
            clip_id=clip_id,
            unusable_reason=unusable,
            title=title,
            description=description or None,
            duration_s=_single_duration(result.resources),
            thumbnail_url=_media_url(result.image_url[0] if result.image_url else None),
            page_url=ITEM_URL.format(clip_id=clip_id),
            creator=creator,
            date=result.date,
            # Search results have no rights field, and fetching every item would cost one request per hit.
            license=licenses.unknown_license(self._parts(title, creator, clip_id)),
        )

    async def _fetch_page(self, query: str, page: int, size: int, deadline: float) -> ProviderPage:
        params: dict[str, str | int] = {"q": query, "fo": "json", "c": size, "sp": page, "at": "results,pagination"}
        body = await self._http.get_json(self.info.id, self._politeness, SEARCH_URL, params=params, deadline=deadline, accept=_is_ok)
        try:
            parsed = _SearchBody.model_validate(body)
        except ValidationError:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=self.info.id, detail="unexpected search response shape") from None
        clips: list[Clip] = []
        for position, raw in enumerate(parsed.results):
            try:
                clip = self._clip(_Result.model_validate(raw))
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
            return await self._fetch_page(request.query, page, size, request.deadline)

        return await fetch_page_window(request.offset, request.size, fetch)

    def _license(self, item: _Item, title: str, creator: str | None, clip_id: str) -> License:
        statement = _text(item.rights)
        # The Library asks for its credit line; it reads better than a catalogue name with a role suffix.
        credit = _CREDIT_RE.search(statement)
        parts = self._parts(title, credit.group(1).strip() if credit else creator, clip_id)
        first_rights = _text(item.rights[0] if isinstance(item.rights, list) and item.rights else item.rights)
        if _NKR_RE.match(_text(item.rights_advisory)) or _NKR_RE.match(first_rights):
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
        renditions, view_only = _renditions(parsed.resources)
        description = licenses.strip_html(item.summary[0], max_len=_DESCRIPTION_MAX) if item.summary else ""
        clip = Clip(
            source=self.info.id,
            clip_id=clip_id,
            title=title,
            description=description or None,
            duration_s=_single_duration(parsed.resources),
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
        chosen = pick_rendition(details.renditions, rendition, source=self.info.id)
        return DownloadTarget(url=chosen.url, rendition=chosen, suggested_ext=chosen.container)


PROVIDER: Final[ProviderFactory] = LocProvider
