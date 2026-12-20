"""FootageService: fan-out across search lanes, deadlines, filtering, dedupe, ranking and pagination.

A lane is one (source, media type) pair that the query asks for and the provider supports. The service never branches
on a source's identity; everything source-specific comes from ``ProviderInfo``.
"""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from openfootage import cursor
from openfootage.cache import TTLCache
from openfootage.config import Settings
from openfootage.download import default_download_dir
from openfootage.download import download as download_file
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError, SourceWarning
from openfootage.http import HttpClient, create_client
from openfootage.models import ClipDetails, DownloadResult, HiddenCounts, MediaType, SearchQuery, SearchResult, SourcesResult
from openfootage.providers.base import MetadataFilters, ProviderPage, ProviderSearch, supported_media_types, validate_clip_id
from openfootage.ranking import Candidate, Verdict, classify, dedupe, rank, to_hit
from openfootage.registry import RegisteredProvider, Registry

logger = logging.getLogger(__name__)

_HIDDEN_FIELD: dict[Verdict, str] = {
    Verdict.NON_COMMERCIAL: "non_commercial",
    Verdict.UNKNOWN_LICENSE: "unknown_license",
    Verdict.LOW_CONFIDENCE: "low_confidence",
    Verdict.FILTERED: "filtered",
    Verdict.UNVERIFIED: "unverified",
}


@dataclass(frozen=True)
class _Lane:
    key: str
    source: str
    media_type: MediaType


@dataclass(frozen=True)
class _Fetched:
    source: str
    lane: str
    request: ProviderSearch
    page: ProviderPage | None
    warning: SourceWarning | None


def _warning(error: OpenFootageError, source: str) -> SourceWarning:
    warning = error.to_warning()
    return warning if warning.source is not None else warning.model_copy(update={"source": source})


def _dropped_warning(source: str, dropped: int, native: int, skipped: int) -> SourceWarning:
    detail = f"{dropped} of {native} records in this page could not be used"
    if skipped:
        detail += f"; {skipped} visible result{'s' if skipped != 1 else ''} in the same page were skipped"
    return ProviderError(ErrorCode.UPSTREAM_ERROR, source=source, detail=detail).to_warning()


class FootageService:
    def __init__(self, registry: Registry, http: HttpClient, settings: Settings, *, clock: Callable[[], float] = time.monotonic) -> None:
        self.registry = registry
        self.http = http
        self.settings = settings
        self._clock = clock

    @classmethod
    @asynccontextmanager
    async def open(cls, settings: Settings) -> AsyncIterator[Self]:
        """Create the shared HTTP client, the native-request cache and the registry for the lifetime of the block."""
        cache: TTLCache[str, bytes] = TTLCache(ttl_s=settings.cache_ttl_s, max_bytes=settings.cache_max_bytes, size_of=len)
        async with create_client(settings) as client:
            http = HttpClient(client, cache=cache)
            yield cls(Registry.load(http, settings), http, settings)

    async def list_sources(self) -> SourcesResult:
        return self.registry.sources()

    def _timeout(self, registered: RegisteredProvider) -> float:
        return registered.provider.info.politeness(self.settings).timeout_s

    def max_bytes_for(self, media_type: MediaType) -> int:
        """The configured download size cap for one media type."""
        return self.settings.max_image_bytes if media_type is MediaType.IMAGE else self.settings.max_download_bytes

    def _lanes(self, q: SearchQuery, registered: dict[str, RegisteredProvider]) -> list[_Lane]:
        lanes: list[_Lane] = []
        for source, entry in registered.items():
            supported = supported_media_types(entry.provider.info)
            lanes.extend(_Lane(cursor.lane_key(source, m), source, m) for m in MediaType if m in q.media_types and m in supported)
        return lanes

    async def _fetch(self, lane: _Lane, registered: RegisteredProvider, request: ProviderSearch) -> _Fetched:
        # Only the overall search deadline (enforced by ``search``) bounds a provider's search: one search may make two
        # page requests plus retries, each with its own per-request timeout from the provider's politeness settings.
        source = lane.source
        try:
            page = await registered.provider.search(request)
        except TimeoutError:
            error = ProviderError(ErrorCode.UPSTREAM_TIMEOUT, source=source, seconds=f"{self._timeout(registered):g}")
            return _Fetched(source, lane.key, request, None, error.to_warning())
        except OpenFootageError as exc:
            return _Fetched(source, lane.key, request, None, _warning(exc, source))
        except Exception as exc:  # a provider bug must cost one source, not the whole search
            logger.warning("provider %s raised during search", source, exc_info=True)
            # Only the class name: messages of arbitrary exceptions can contain URLs or secrets.
            error = ProviderError(ErrorCode.UPSTREAM_ERROR, source=source, detail=type(exc).__name__)
            return _Fetched(source, lane.key, request, None, error.to_warning())
        clips = tuple(clip.model_copy(update={"origin": registered.origin}) for clip in page.clips)
        return _Fetched(source, lane.key, request, page.model_copy(update={"clips": clips}), None)

    async def search(self, q: SearchQuery) -> SearchResult:
        sources = self.registry.resolve_sources(q.sources, q.media_types)
        registered = {source: self.registry.get(source) for source in sources}
        lanes = self._lanes(q, registered)
        by_key = {lane.key: lane for lane in lanes}
        qh = cursor.query_hash(q, sources)
        if q.cursor is not None:
            max_offsets = {lane.key: registered[lane.source].provider.info.max_offset for lane in lanes}
            state = cursor.decode(q.cursor, expected_qh=qh, sources=by_key, max_offsets=max_offsets)
        else:
            state = cursor.initial_state(q, sources, lanes=list(by_key))

        deadline = self._clock() + self.settings.search_deadline_s
        warnings: list[SourceWarning] = []
        outcomes: dict[str, cursor.Success | cursor.Failure] = {}
        tasks: dict[str, asyncio.Task[_Fetched]] = {}
        for lane in lanes:
            position = state.p[lane.key]
            if position.done:
                continue
            info = registered[lane.source].provider.info
            size = min(info.max_page_size, q.limit)
            if info.max_offset is not None:
                size = min(size, info.max_offset - position.off)
                if size <= 0:
                    warnings.append(ProviderError(ErrorCode.DEEP_PAGING_LIMIT, source=lane.source).to_warning())
                    outcomes[lane.key] = cursor.Success(
                        native_count=0, size=1, clip_count=0, consumed_flags=(), exhausted=True, native_next=None
                    )
                    continue
            is_video = lane.media_type is MediaType.VIDEO
            filters = MetadataFilters(
                min_height=q.min_height,
                min_duration_s=q.min_duration_s if is_video else None,
                max_duration_s=q.max_duration_s if is_video else None,
                min_width=q.min_width,
                orientation=q.orientation,
            )
            request = ProviderSearch(
                query=q.query,
                offset=position.off,
                size=size,
                native=position.native,
                filters=filters,
                deadline=deadline,
                media_type=lane.media_type,
                commercial_only=q.commercial_only,
            )
            tasks[lane.key] = asyncio.create_task(self._fetch(lane, registered[lane.source], request))

        fetched: list[_Fetched] = []
        if tasks:
            done, pending = await asyncio.wait(tasks.values(), timeout=max(0.0, deadline - self._clock()))
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for key, task in tasks.items():
                if task in done:
                    fetched.append(task.result())
                else:
                    warnings.append(ProviderError(ErrorCode.DEADLINE_EXCEEDED, source=by_key[key].source).to_warning())
                    outcomes[key] = cursor.Failure()

        candidates: dict[str, list[Candidate]] = {}
        for item in fetched:
            if item.page is None:
                assert item.warning is not None
                warnings.append(item.warning)
                outcomes[item.lane] = cursor.Failure()
                continue
            warnings.extend(item.page.warnings)
            off = item.request.offset
            lane_type = item.request.media_type
            candidates[item.lane] = [
                # A clip of another media type than its lane breaks the protocol: it is hidden, never shown.
                classify(clip, off + index, q) if clip.media_type is lane_type else Candidate(clip, off + index, Verdict.FILTERED, ())
                for index, clip in enumerate(item.page.clips)
            ]

        everything = [c for group in candidates.values() for c in group]
        kept, duplicates = dedupe(everything)
        visible = [c for c in kept if c.verdict is Verdict.VISIBLE]
        emitted = rank(visible, q.query)[: q.limit]
        emitted_ids = {id(c) for c in emitted}
        duplicate_ids = {id(c) for c in duplicates}

        hidden = HiddenCounts()
        for item in fetched:
            if item.page is None:
                continue
            group = candidates[item.lane]
            flags = [id(c) in emitted_ids or id(c) in duplicate_ids or c.verdict is not Verdict.VISIBLE for c in group]
            whole_window = len(group) != item.page.native_count
            consumed = len(group) if whole_window else cursor.consumed_prefix(flags)
            counts: dict[str, int] = {"filtered": item.page.native_count - len(group)}
            if whole_window:
                # The protocol asks providers for one clip per native record; a provider that drops records makes
                # positions ambiguous, so the window is consumed whole and outranked visible clips are lost: say so.
                skipped = sum(1 for c in group if c.verdict is Verdict.VISIBLE and id(c) not in emitted_ids and id(c) not in duplicate_ids)
                warnings.append(_dropped_warning(item.source, item.page.native_count - len(group), item.page.native_count, skipped))
            for candidate in group[:consumed]:
                field = "duplicates" if id(candidate) in duplicate_ids else _HIDDEN_FIELD.get(candidate.verdict)
                if field is not None:
                    counts[field] = counts.get(field, 0) + 1
            hidden = hidden + HiddenCounts(**counts)
            outcomes[item.lane] = cursor.Success(
                native_count=item.page.native_count,
                size=item.request.size,
                clip_count=len(group),
                consumed_flags=flags,
                exhausted=item.page.exhausted,
                native_next=item.page.native_next,
            )

        advanced = cursor.advance(state, outcomes)
        for key in advanced.gave_up:
            warnings.append(ProviderError(ErrorCode.SOURCE_GAVE_UP, source=cursor.lane_source(key)).to_warning())
        for key in advanced.empty_progress:
            detail = "an empty page without marking the end of results"
            warnings.append(ProviderError(ErrorCode.UPSTREAM_ERROR, source=cursor.lane_source(key), detail=detail).to_warning())
        return SearchResult(
            hits=tuple(to_hit(c) for c in emitted),
            next_cursor=cursor.encode(advanced.state),
            warnings=tuple(warnings),
            hidden=hidden,
        )

    async def details(self, source: str, clip_id: str) -> ClipDetails:
        registered = self.registry.get(source)
        clip_id = validate_clip_id(registered.provider.info, clip_id)
        try:
            async with asyncio.timeout(self.settings.search_deadline_s):
                details = await registered.provider.details(clip_id)
        except TimeoutError:
            raise ProviderError(ErrorCode.UPSTREAM_TIMEOUT, source=source, seconds=f"{self.settings.search_deadline_s:g}") from None
        return details.model_copy(update={"clip": details.clip.model_copy(update={"origin": registered.origin})})

    async def download(
        self, source: str, clip_id: str, rendition: str = "best", *, download_dir: Path | None = None, max_bytes: int | None = None
    ) -> DownloadResult:
        """Download one rendition with its ``.license.json`` sidecar; an identical earlier download is not fetched again,
        but it is returned with the current licence (its sidecar is updated when the licence changed).

        ``best``/``smallest`` are resolved to a concrete rendition id before the idempotency check.
        """
        if max_bytes is not None and max_bytes <= 0:
            raise OpenFootageError(ErrorCode.INVALID_ARGUMENT, detail="max_bytes must be a positive number of bytes")
        registered = self.registry.get(source)
        provider = registered.provider
        clip_id = validate_clip_id(provider.info, clip_id)
        details = await self.details(source, clip_id)
        limit = self.max_bytes_for(details.clip.media_type) if max_bytes is None else max_bytes
        try:
            async with asyncio.timeout(self.settings.search_deadline_s):
                target = await provider.resolve_download(clip_id, rendition)
        except TimeoutError:
            raise ProviderError(ErrorCode.UPSTREAM_TIMEOUT, source=source, seconds=f"{self.settings.search_deadline_s:g}") from None
        root = download_dir or self.settings.download_dir or default_download_dir()
        return await download_file(
            self.http, provider, details.clip, target, root=root, max_bytes=limit, politeness=provider.info.politeness(self.settings)
        )
