"""The provider protocol and the helpers every provider shares."""

import re
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from enum import StrEnum
from typing import Final, Protocol, Self

from pydantic import Field, model_validator

from openfootage.config import Settings
from openfootage.cursor import page_window
from openfootage.errors import ErrorCode, OpenFootageError, SourceWarning
from openfootage.http import HttpClient, Politeness
from openfootage.licenses import AttributionParts, unknown_license
from openfootage.models import Clip, ClipDetails, Rendition, StrictModel

PROTOCOL_VERSION: Final = 1

# Encoded forms of ".", "/" and "\" have no business in a clip id, whatever a provider's own pattern allows.
_FORBIDDEN_IN_CLIP_ID: Final = re.compile(r"[/\\\x00-\x1f\x7f]|%2e|%2f|%5c|%00", re.IGNORECASE)


class Paging(StrEnum):
    OFFSET = "offset"
    PAGE = "page"
    TOKEN = "token"


class ServerFilter(StrEnum):
    DURATION = "duration"
    MIN_HEIGHT = "min_height"
    LICENSE = "license"


class ProviderInfo(StrictModel):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{1,31}$")
    name: str
    homepage: str
    terms_url: str
    license_summary: str
    protocol_version: int
    requires_key: str | None = None
    default_enabled: bool = True
    paging: Paging
    max_page_size: int = Field(ge=1, le=500)
    max_offset: int | None = None
    server_side_filters: frozenset[ServerFilter] = frozenset()
    max_concurrency: int = Field(default=2, ge=1, le=8)
    min_interval_s: float = Field(default=0.0, ge=0)
    timeout_s: float | None = None
    download_host_suffixes: tuple[str, ...]
    clip_id_pattern: str

    def politeness(self, settings: Settings) -> Politeness:
        timeout = self.timeout_s if self.timeout_s is not None else settings.provider_timeout_s
        return Politeness(max_concurrency=self.max_concurrency, min_interval_s=self.min_interval_s, timeout_s=timeout)


class MetadataFilters(StrictModel):
    min_height: int | None = None
    min_duration_s: float | None = None
    max_duration_s: float | None = None


class ProviderSearch(StrictModel):
    query: str
    offset: int = Field(ge=0)
    size: int = Field(ge=1)
    native: str | None = None
    filters: MetadataFilters
    deadline: float  # monotonic deadline for retries; never part of a cache key


class ProviderPage(StrictModel):
    clips: tuple[Clip, ...]
    native_count: int = Field(ge=0)  # native results covered by this window, including any the provider dropped
    exhausted: bool
    total: int | None = None
    native_next: str | None = None
    warnings: tuple[SourceWarning, ...] = ()

    @model_validator(mode="after")
    def _clips_within_native(self) -> Self:
        if len(self.clips) > self.native_count:
            raise ValueError("a page cannot hold more clips than the native results it covers")
        return self


class DownloadTarget(StrictModel):
    url: str
    rendition: Rendition
    suggested_ext: str


class Provider(Protocol):
    @property
    def info(self) -> ProviderInfo: ...

    async def search(self, request: ProviderSearch) -> ProviderPage: ...

    async def details(self, clip_id: str) -> ClipDetails: ...

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        """``rendition`` is a concrete id or ``best``/``smallest``; the returned rendition id is always concrete."""
        ...


ProviderFactory = Callable[[HttpClient, Settings], Provider]


def validate_clip_id(info: ProviderInfo, clip_id: str) -> str:
    """Return the NFC-normalised clip id, or raise ``INVALID_ARGUMENT`` if it does not match the provider's pattern."""
    normalised = unicodedata.normalize("NFC", clip_id)
    if normalised in (".", "..") or _FORBIDDEN_IN_CLIP_ID.search(normalised) or re.fullmatch(info.clip_id_pattern, normalised) is None:
        raise OpenFootageError(ErrorCode.INVALID_ARGUMENT, source=info.id, detail=f"clip_id is not a valid id for source '{info.id}'")
    return normalised


def unusable_clip(info: ProviderInfo, position: int, reason: str) -> Clip:
    """A placeholder for a native record that cannot be mapped (no or unsafe id, wrong shape, not an item).

    Providers return one of these instead of dropping the record, so a page always holds one clip per native record
    and cursor positions stay exact. Such a clip is always hidden (counted as ``filtered``) and never shown.
    """
    title = f"unusable record {position}"
    parts = AttributionParts(title=title, author=None, source_name=info.name, page_url=info.homepage)
    return Clip(
        source=info.id,
        clip_id=f"unusable-{position}",
        unusable_reason=reason,
        title=title,
        page_url=info.homepage,
        license=unknown_license(parts),
    )


def _size_key(rendition: Rendition) -> tuple[int, int, int]:
    return (rendition.height or 0, rendition.width or 0, rendition.bytes or 0)


def pick_rendition(renditions: Sequence[Rendition], wanted: str, *, source: str | None = None) -> Rendition:
    """Select by id, or ``best`` (largest frame, then bytes) / ``smallest`` (fewest known bytes, then smallest frame)."""
    if renditions:
        if wanted == "best":
            return max(renditions, key=_size_key)
        if wanted == "smallest":
            return min(renditions, key=lambda r: (r.bytes is None, r.bytes or 0, *_size_key(r)))
        for rendition in renditions:
            if rendition.id == wanted:
                return rendition
    raise OpenFootageError(ErrorCode.RENDITION_NOT_FOUND, source=source, rendition=wanted)


async def fetch_page_window(off: int, size: int, fetch_page: Callable[[int, int], Awaitable[ProviderPage]]) -> ProviderPage:
    """Serve an offset window from a page-based API with at most two page requests.

    ``fetch_page(page_number, page_size)`` returns one native page with one clip per native record (unmappable
    records become ``unusable_clip`` placeholders), so slicing clips by native positions is exact.
    """
    clips: list[Clip] = []
    native_count = 0
    exhausted = False
    total: int | None = None
    warnings: list[SourceWarning] = []
    for index, (page_number, page_size, window) in enumerate(page_window(off, size)):
        page = await fetch_page(page_number, page_size)
        if index == 0:
            total = page.total
        clips.extend(page.clips[window])
        native_count += len(range(page.native_count)[window])
        warnings.extend(page.warnings)
        # A short native page means the API has nothing further, so the second page is never requested.
        if page.exhausted or page.native_count < page_size:
            exhausted = True
            break
    return ProviderPage(clips=tuple(clips), native_count=native_count, exhausted=exhausted, total=total, warnings=tuple(warnings))
