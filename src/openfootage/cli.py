"""Command-line interface: a thin translation layer between the terminal and ``FootageService``.

Results go to stdout (rich tables, or the tool's structured content with ``--json``); logs and errors go to stderr.
Errors print the model-facing message and exit with 2 for user errors or 1 for upstream and internal failures.
"""

import asyncio
import logging
import sys
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from typing import Annotated, Final, NoReturn, TypeVar

import typer
from pydantic import BaseModel, ValidationError
from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, SourceWarning
from openfootage.models import ClipDetails, Confidence, DownloadResult, HiddenCounts, SearchQuery, SearchResult, SourcesResult
from openfootage.service import FootageService

logger = logging.getLogger(__name__)

T = TypeVar("T")

USER_ERRORS: Final = frozenset(
    {
        ErrorCode.INVALID_ARGUMENT,
        ErrorCode.INVALID_CURSOR,
        ErrorCode.UNKNOWN_SOURCE,
        ErrorCode.SOURCE_DISABLED,
        ErrorCode.MISSING_API_KEY,
        ErrorCode.API_KEY_REJECTED,
        ErrorCode.CLIP_NOT_FOUND,
        ErrorCode.RENDITION_NOT_FOUND,
        ErrorCode.DOWNLOAD_TOO_LARGE,
    }
)

# Replaced in tests with a factory that builds the service from fake providers.
open_service: Callable[[Settings], AbstractAsyncContextManager[FootageService]] = FootageService.open

app = typer.Typer(name="openfootage", add_completion=False, rich_markup_mode=None)

JsonFlag = Annotated[bool, typer.Option("--json", help="Print the result as JSON (the MCP tool's structured content).")]


@app.callback(invoke_without_command=True)
def _root(ctx: typer.Context) -> None:
    """Search openly licensed and public-domain video footage."""
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(0)


def exit_code_for(error: OpenFootageError) -> int:
    """2 for errors the user can fix by changing the command, 1 for upstream and internal failures."""
    return 2 if error.code in USER_ERRORS else 1


def _fail(error: OpenFootageError) -> NoReturn:
    typer.echo(f"Error: {error.model_message()}", err=True)
    raise typer.Exit(exit_code_for(error))


def _invalid(exc: ValidationError) -> OpenFootageError:
    detail = "; ".join(f"{'.'.join(str(part) for part in err['loc']) or 'value'}: {err['msg']}" for err in exc.errors())
    return OpenFootageError(ErrorCode.INVALID_ARGUMENT, detail=detail)


def _configure_logging(level: str) -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("openfootage").setLevel(level)
    # httpx logs full request URLs (secrets included) at INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)


def _settings() -> Settings:
    try:
        settings = Settings()
    except ValidationError as exc:
        _fail(_invalid(exc))
    _configure_logging(settings.log_level)
    return settings


def _run(call: Callable[[FootageService], Awaitable[T]]) -> T:
    settings = _settings()

    async def go() -> T:
        async with open_service(settings) as service:
            return await call(service)

    try:
        return asyncio.run(go())
    except OpenFootageError as exc:
        _fail(exc)
    except Exception:
        logger.exception("unexpected error")
        _fail(OpenFootageError(ErrorCode.INTERNAL))


def _print_json(result: BaseModel) -> None:
    typer.echo(result.model_dump_json(indent=2))


def _console() -> Console:
    return Console(file=sys.stdout)


def _tristate(value: bool | None) -> str:
    return "unknown" if value is None else ("yes" if value else "no")


def _opt(value: object) -> str:
    return "-" if value is None else str(value)


def _say(console: Console, text: str) -> None:
    console.print(text, markup=False, highlight=False, soft_wrap=True)


def _print_warnings(console: Console, warnings: tuple[SourceWarning, ...]) -> None:
    for warning in warnings:
        _say(console, f"Warning ({warning.code}): {warning.message}")


def _hidden_line(hidden: HiddenCounts) -> str | None:
    parts = [f"{name}={count}" for name, count in hidden.model_dump().items() if count]
    return f"Hidden: {', '.join(parts)}" if parts else None


_KEY_COLUMNS: Final = frozenset({"id", "source", "clip_id", "rendition", "field"})


def _table(*headers: str, show_header: bool = True) -> Table:
    """A table whose cells wrap instead of being cut off, so ids, paths and cursors are always copyable."""
    table = Table(show_header=show_header)
    for header in headers:
        table.add_column(header, overflow="fold", no_wrap=header in _KEY_COLUMNS)
    return table


def _key_value_table(rows: list[tuple[str, object]]) -> Table:
    table = _table("field", "value", show_header=False)
    for name, value in rows:
        table.add_row(name, _opt(value))
    return table


SEARCH_TITLE_MAX: Final = 60


def _shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _duration(seconds: float | None) -> str:
    """``m:ss`` or ``h:mm:ss``, rounded to the second; ``-`` when unknown."""
    if seconds is None:
        return "-"
    minutes, secs = divmod(int(seconds + 0.5), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _search_table(result: SearchResult) -> Table:
    """Fits an 80-column terminal: source and clip id share a cell (both copyable, the id wraps but is never cut),
    long titles are shortened with an ellipsis, and commercial use sits above its confidence in one cell.
    ``details`` shows the full license."""
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False, expand=True)
    table.add_column("source / clip_id", overflow="fold", ratio=1, min_width=16)
    table.add_column("title", overflow="fold", ratio=1, min_width=12)
    table.add_column("length", no_wrap=True, justify="right")
    table.add_column("commercial use", no_wrap=True, min_width=len("collection-default"))
    for hit in result.hits:
        table.add_row(
            Text(f"{hit.source}\n{hit.clip_id}"),
            Text(_shorten(hit.title, SEARCH_TITLE_MAX)),
            Text(_duration(hit.duration_s) + (f"\n{hit.height}p" if hit.height else "")),
            Text(f"{_tristate(hit.license.commercial_use)}\n{hit.license.confidence}"),
        )
    return table


@app.command()
def sources(as_json: JsonFlag = False) -> None:
    """List the footage sources and whether each one is enabled."""
    result: SourcesResult = _run(lambda service: service.list_sources())
    if as_json:
        _print_json(result)
        return
    table = _table("id", "name", "enabled", "origin", "license", "note")
    for source in result.sources:
        table.add_row(
            source.id, source.name, "yes" if source.enabled else "no", source.origin, source.license_summary, source.disabled_reason or ""
        )
    console = _console()
    console.print(table)
    _print_warnings(console, result.warnings)


@app.command()
def search(
    query: Annotated[str, typer.Argument(help="What to look for, e.g. 'apollo 11 launch'.")],
    source: Annotated[list[str] | None, typer.Option("--source", "-s", help="Search only this source (repeatable).")] = None,
    all_licenses: Annotated[bool, typer.Option("--all-licenses", help="Also show clips not cleared for commercial use.")] = False,
    include_unknown: Annotated[
        bool, typer.Option("--include-unknown", help="Also show clips whose commercial-use status is unknown.")
    ] = False,
    min_confidence: Annotated[
        Confidence, typer.Option("--min-confidence", help="Lowest license confidence to show (commercial-only searches).")
    ] = Confidence.INFERRED,
    min_height: Annotated[int | None, typer.Option("--min-height", help="Minimum video height in pixels.")] = None,
    min_duration: Annotated[float | None, typer.Option("--min-duration", help="Minimum duration in seconds.")] = None,
    max_duration: Annotated[float | None, typer.Option("--max-duration", help="Maximum duration in seconds.")] = None,
    strict_filters: Annotated[
        bool, typer.Option("--strict-filters", help="Hide clips whose height or duration is unknown instead of flagging them.")
    ] = False,
    limit: Annotated[int, typer.Option("--limit", help="Results per page (1-50).")] = 10,
    cursor: Annotated[str | None, typer.Option("--cursor", help="Continue from a previous page's next cursor.")] = None,
    as_json: JsonFlag = False,
) -> None:
    """Search all enabled sources for footage."""
    try:
        q = SearchQuery.from_args(
            query=query,
            sources=source or None,
            commercial_only=not all_licenses,
            include_unknown=include_unknown,
            min_confidence=min_confidence,
            min_height=min_height,
            min_duration_s=min_duration,
            max_duration_s=max_duration,
            strict_filters=strict_filters,
            limit=limit,
            cursor=cursor,
        )
    except ValidationError as exc:
        _fail(_invalid(exc))
    result: SearchResult = _run(lambda service: service.search(q))
    if as_json:
        _print_json(result)
        return
    console = _console()
    if result.hits:
        console.print(_search_table(result))
    else:
        _say(console, "No results.")
    hidden = _hidden_line(result.hidden)
    if hidden:
        _say(console, hidden)
    _print_warnings(console, result.warnings)
    if result.next_cursor is not None:
        _say(console, f"More results: repeat the search with --cursor {result.next_cursor}")


@app.command()
def details(
    source: Annotated[str, typer.Argument(help="Source id, e.g. nasa.")],
    clip_id: Annotated[str, typer.Argument(help="Clip id from a search result.")],
    as_json: JsonFlag = False,
) -> None:
    """Show full metadata, the full license and the downloadable renditions of one clip."""
    result: ClipDetails = _run(lambda service: service.details(source, clip_id))
    if as_json:
        _print_json(result)
        return
    clip, lic = result.clip, result.clip.license
    info = _key_value_table(
        [
            ("source", clip.source),
            ("clip_id", clip.clip_id),
            ("title", clip.title),
            ("description", clip.description),
            ("duration_s", clip.duration_s),
            ("width", clip.width),
            ("height", clip.height),
            ("creator", clip.creator),
            ("date", clip.date),
            ("page_url", clip.page_url),
            ("license", lic.id),
            ("basis", lic.basis),
            ("confidence", lic.confidence),
            ("commercial_use", _tristate(lic.commercial_use)),
            ("attribution_required", _tristate(lic.attribution_required)),
            ("caveats", ", ".join(sorted(lic.caveats)) or None),
            ("attribution", lic.attribution_text),
        ]
    )
    renditions = _table("rendition", "container", "height", "bytes")
    for rendition in result.renditions:
        renditions.add_row(rendition.id, rendition.container, _opt(rendition.height), _opt(rendition.bytes))
    console = _console()
    console.print(info)
    console.print(renditions)


@app.command()
def download(
    source: Annotated[str, typer.Argument(help="Source id, e.g. nasa.")],
    clip_id: Annotated[str, typer.Argument(help="Clip id from a search result.")],
    rendition: Annotated[str, typer.Option("--rendition", help="Rendition id from 'details', or 'best' or 'smallest'.")] = "best",
    download_dir: Annotated[Path | None, typer.Option("--download-dir", help="Directory to save into.")] = None,
    max_bytes: Annotated[int | None, typer.Option("--max-bytes", help="Refuse downloads larger than this many bytes.")] = None,
    as_json: JsonFlag = False,
) -> None:
    """Download one rendition of a clip together with its .license.json sidecar."""
    result: DownloadResult = _run(
        lambda service: service.download(source, clip_id, rendition, download_dir=download_dir, max_bytes=max_bytes)
    )
    if as_json:
        _print_json(result)
        return
    table = _key_value_table(
        [
            ("path", result.path),
            ("sidecar", result.sidecar_path),
            ("rendition", result.rendition),
            ("bytes", result.bytes),
            ("sha256", result.sha256),
            ("already_present", "yes" if result.already_present else "no"),
            ("license", result.license.id),
            ("commercial_use", _tristate(result.license.commercial_use)),
            ("attribution", result.license.attribution_text),
        ]
    )
    _console().print(table)


@app.command()
def serve() -> None:
    """Run the MCP server over stdio (for MCP clients such as Claude Code, Claude Desktop or Cursor)."""
    _settings()  # validates the environment and sends logs to stderr; stdout belongs to the protocol
    # Imported lazily so the other commands never load the MCP SDK.
    from openfootage.server import run

    run(transport="stdio")


def main() -> None:
    app()
