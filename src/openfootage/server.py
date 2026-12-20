"""MCP server: four thin tools over ``FootageService``, stdio transport only.

Tools only translate arguments and errors; every rule lives in the service. stdout carries the protocol, so
logging goes to stderr only.
"""

import inspect
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Annotated, Final, Literal, TypeVar

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

from openfootage import __version__
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.models import ClipDetails, Confidence, DownloadResult, Orientation, SearchQuery, SearchResult, SourcesResult
from openfootage.redact import RedactingFilter
from openfootage.service import FootageService

logger = logging.getLogger(__name__)

_T = TypeVar("_T")
ServiceOpener = Callable[[Settings], AbstractAsyncContextManager[FootageService]]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]

# These log full request URLs (query strings included) at INFO/DEBUG.
_NOISY_LOGGERS: Final = ("httpx", "httpcore")

INSTRUCTIONS: Final = (
    "Search openly licensed and public-domain video footage and still images across several archives. "
    "Typical flow: search_footage -> get_clip_details -> download_clip. search_footage returns video by default: pass "
    'media_types=["image"] for stills or ["video","image"] for both. License data is reported as found in each '
    "source and is not legal advice; verify the license on the item's page before publishing."
)

_READ_ONLY_OPEN_WORLD: Final = ToolAnnotations(read_only_hint=True, open_world_hint=True)

SourceArg = Annotated[str, Field(description="Source id from list_sources, for example 'nasa'.")]
ClipIdArg = Annotated[str, Field(description="Item id (clip_id) exactly as returned by search_footage.")]
MediaTypeName = Literal["video", "image"]


def configure_logging(level: LogLevel = "WARNING") -> None:
    """Send all logging to stderr with secrets redacted; httpx/httpcore never log below WARNING."""
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    for name in _NOISY_LOGGERS:
        logging.getLogger(name).setLevel(max(logging.WARNING, logging.getLevelNamesMapping()[level]))


async def _guard(call: Awaitable[_T]) -> _T:
    try:
        return await call
    except OpenFootageError as exc:
        raise ToolError(exc.model_message()) from None
    except Exception:
        logger.exception("tool call failed")
        raise ToolError(OpenFootageError(ErrorCode.INTERNAL).model_message()) from None


def _service(ctx: Context[FootageService]) -> FootageService:
    return ctx.request_context.lifespan_context


async def list_sources(ctx: Context[FootageService]) -> SourcesResult:
    """List every source with whether it is enabled, why not if disabled, its media types and a summary of its license terms.

    Use it to pick ids for the `sources` argument of search_footage, or after an unknown or disabled source error.
    """
    return await _guard(_service(ctx).list_sources())


async def search_footage(
    query: Annotated[str, Field(description="What the footage shows, in plain words (1-200 characters).")],
    media_types: Annotated[
        list[MediaTypeName] | None,
        Field(description='Kinds of item to return: ["video"] (the default), ["image"] for still images, or ["video","image"].'),
    ] = None,
    sources: Annotated[
        list[str] | None, Field(description="Source ids to search; omit to search every enabled source that has the media types.")
    ] = None,
    commercial_only: Annotated[
        bool, Field(description="Only return clips whose license allows commercial use. Set false to see every license.")
    ] = True,
    include_unknown: Annotated[
        bool, Field(description="With commercial_only, also return clips whose commercial use is unknown (commercial_use=null).")
    ] = False,
    min_confidence: Annotated[
        Confidence, Field(description="Lowest license confidence to return; only applies with commercial_only=true.")
    ] = Confidence.INFERRED,
    min_height: Annotated[int | None, Field(description="Minimum frame height in pixels, for example 1080.")] = None,
    min_width: Annotated[int | None, Field(description="Minimum frame width in pixels, for example 1920.")] = None,
    orientation: Annotated[
        Orientation | None, Field(description="landscape, portrait or square (aspect ratio 0.9-1.1), from the item's size.")
    ] = None,
    min_duration_s: Annotated[float | None, Field(description="Minimum duration in seconds (video only).")] = None,
    max_duration_s: Annotated[float | None, Field(description="Maximum duration in seconds (video only).")] = None,
    strict_filters: Annotated[
        bool,
        Field(description="Hide items whose size or duration is unknown instead of returning them marked in unverified_filters."),
    ] = False,
    exclude_ai_generated: Annotated[
        bool, Field(description="Hide items the source flags as made with generative AI. Set false to include them.")
    ] = True,
    limit: Annotated[int, Field(description="Hits per page, 1-50.")] = 10,
    cursor: Annotated[str | None, Field(description="next_cursor from the previous page of the same search; omit for page one.")] = None,
    *,
    ctx: Context[FootageService],
) -> SearchResult:
    """Search openly licensed and public-domain video and still images across sources; return one page of compact hits.

    Video only unless `media_types` says otherwise; each hit has a `media_type`. Each hit's license has
    `commercial_use`: true, false, or null meaning unknown. `hidden` counts the items that were filtered out, by
    reason. `warnings` lists sources that failed or were cut short; the other sources still answer.
    While `next_cursor` is not null, call again with the same arguments and that cursor to get more hits.
    Licenses are reported as the sources state them: verify them yourself before use.
    """

    async def run() -> SearchResult:
        try:
            q = SearchQuery.from_args(
                query=query,
                sources=sources,
                commercial_only=commercial_only,
                include_unknown=include_unknown,
                min_confidence=min_confidence,
                min_height=min_height,
                min_duration_s=min_duration_s,
                max_duration_s=max_duration_s,
                strict_filters=strict_filters,
                limit=limit,
                cursor=cursor,
                **({} if media_types is None else {"media_types": media_types}),
                min_width=min_width,
                orientation=orientation,
                exclude_ai_generated=exclude_ai_generated,
            )
        except ValidationError as exc:
            detail = "; ".join(f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}" for err in exc.errors())
            raise OpenFootageError(ErrorCode.INVALID_ARGUMENT, detail=detail) from None
        return await _service(ctx).search(q)

    return await _guard(run())


async def get_clip_details(source: SourceArg, clip_id: ClipIdArg, *, ctx: Context[FootageService]) -> ClipDetails:
    """Get one item's full metadata, its full license (basis, confidence, caveats, attribution text) and its renditions.

    Rendition ids from here can be passed to download_clip. Verify the license on the clip's page before use.
    """
    return await _guard(_service(ctx).details(source, clip_id))


async def download_clip(
    source: SourceArg,
    clip_id: ClipIdArg,
    rendition: Annotated[
        str,
        Field(description="A rendition id from get_clip_details, or 'best' (largest) or 'smallest'. For images both pick web formats."),
    ] = "best",
    *,
    ctx: Context[FootageService],
) -> DownloadResult:
    """Download one rendition of a video or image into the download directory, with a `.license.json` sidecar next to it.

    Downloading the same rendition again returns the existing file with already_present=true. The sidecar records the
    license as reported by the source; verify it yourself before use.
    """
    return await _guard(_service(ctx).download(source, clip_id, rendition))


def _add_tool(server: MCPServer[FootageService], fn: Callable[..., Awaitable[object]], annotations: ToolAnnotations) -> None:
    # Python 3.13+ dedents docstrings at compile time and older versions do not; cleandoc gives every supported
    # version the same tool description.
    server.add_tool(fn, description=inspect.cleandoc(fn.__doc__ or ""), annotations=annotations)


def build_server(settings: Settings | None = None, *, open_service: ServiceOpener = FootageService.open) -> MCPServer[FootageService]:
    """Build the MCP server; its lifespan opens one ``FootageService`` (HTTP client, cache, registry) per session."""
    resolved = settings or Settings()

    @asynccontextmanager
    async def lifespan(_: MCPServer[FootageService]) -> AsyncIterator[FootageService]:
        async with open_service(resolved) as service:
            yield service

    server: MCPServer[FootageService] = MCPServer(
        "openfootage", instructions=INSTRUCTIONS, version=__version__, log_level=None, lifespan=lifespan
    )
    _add_tool(server, list_sources, ToolAnnotations(read_only_hint=True, open_world_hint=False))
    _add_tool(server, search_footage, _READ_ONLY_OPEN_WORLD)
    _add_tool(server, get_clip_details, _READ_ONLY_OPEN_WORLD)
    _add_tool(
        server,
        download_clip,
        ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=True),
    )
    return server


def run_stdio(settings: Settings | None = None) -> None:
    """Serve over stdio until the client disconnects."""
    resolved = settings or Settings()
    configure_logging(resolved.log_level)
    build_server(resolved).run("stdio")


def run(*, transport: Literal["stdio"] = "stdio") -> None:
    """Entry point for ``openfootage serve``; v0.1 supports stdio only."""
    if transport != "stdio":
        raise ValueError(f"unsupported transport: {transport}")
    run_stdio()
