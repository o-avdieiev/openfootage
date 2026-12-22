"""CLI tests: Typer's CliRunner against a FootageService backed by scripted providers; no network."""

import asyncio
import json
import sys
import types
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest
import respx
from typer.testing import CliRunner

from openfootage import cli
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, create_client
from openfootage.models import Confidence, MediaType, Rendition, SearchQuery
from openfootage.providers.base import ProviderFactory
from openfootage.providers.coverr import CoverrProvider
from openfootage.registry import Registry
from openfootage.service import FootageService
from tests.download_support import MP4_BODY
from tests.providers.fake_provider import Script, ScriptedItem, make_scripted_provider

MEDIA_URL = "https://media.scripted.example/alpha/a1-orig.mp4"
RENDITIONS = (Rendition(id="orig.mp4", url=MEDIA_URL, container="mp4", height=1080, bytes=len(MP4_BODY)),)


def no_eps() -> Iterable[EntryPoint]:
    return ()


async def _no_sleep(_: float) -> None:
    return None


def opener(*providers: ProviderFactory) -> Callable[[Settings], AbstractAsyncContextManager[FootageService]]:
    @asynccontextmanager
    async def open_service(settings: Settings) -> AsyncIterator[FootageService]:
        async with create_client(settings) as client:
            http = HttpClient(client, sleep=_no_sleep)
            yield FootageService(Registry.load(http, settings, builtins=providers, entry_points=no_eps), http, settings)

    return open_service


def alpha_items() -> list[ScriptedItem]:
    return [
        ScriptedItem(clip_id="a1", title="Apollo launch", duration_s=12.5, height=1080),
        ScriptedItem(clip_id="a2", title="Apollo landing", commercial=False),
        ScriptedItem(clip_id="a3", title="Apollo splashdown", commercial=None),
    ]


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """CLI runs configure logging against CliRunner's temporary streams; never leak that into later tests."""
    import logging

    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_levels = {name: logging.getLogger(name).level for name in ("openfootage", "httpx", "httpcore")}
    yield
    root.handlers[:] = saved_handlers
    for name, level in saved_levels.items():
        logging.getLogger(name).setLevel(level)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in list(Settings.model_fields):
        monkeypatch.delenv(f"OPENFOOTAGE_{name.upper()}", raising=False)


@pytest.fixture
def providers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    alpha = make_scripted_provider("alpha", Script(items=alpha_items(), renditions=RENDITIONS))
    beta = make_scripted_provider("beta", Script(items=[ScriptedItem(clip_id="b1", title="Beta clip")]), default_enabled=False)
    monkeypatch.setattr(cli, "open_service", opener(alpha, beta))
    yield


def expected_service() -> FootageService:
    """A second, identical service used to compute the structured content the CLI should print."""
    alpha = make_scripted_provider("alpha", Script(items=alpha_items(), renditions=RENDITIONS))
    beta = make_scripted_provider("beta", Script(items=[ScriptedItem(clip_id="b1", title="Beta clip")]), default_enabled=False)
    settings = Settings()
    http = HttpClient(create_client(settings), sleep=_no_sleep)
    return FootageService(Registry.load(http, settings, builtins=(alpha, beta), entry_points=no_eps), http, settings)


runner = CliRunner(env={"COLUMNS": "250"})


# --- help --------------------------------------------------------------------------------------------------------


def test_bare_command_prints_help_and_exits_zero() -> None:
    result = runner.invoke(cli.app, [])
    assert result.exit_code == 0
    for command in ("sources", "search", "details", "download", "serve"):
        assert command in result.stdout


def test_main_runs_app(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(sys, "argv", ["openfootage"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    assert "search" in capsys.readouterr().out


# --- sources -----------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("providers")
def test_sources_table() -> None:
    result = runner.invoke(cli.app, ["sources"])
    assert result.exit_code == 0, result.stderr
    assert "alpha" in result.stdout
    assert "beta" in result.stdout
    assert "off by default" in result.stdout
    assert result.stderr == ""


@pytest.mark.usefixtures("providers")
def test_sources_json_equals_structured_content() -> None:
    result = runner.invoke(cli.app, ["sources", "--json"])
    assert result.exit_code == 0
    expected = asyncio.run(expected_service().list_sources())
    assert json.loads(result.stdout) == expected.model_dump(mode="json")


def test_sources_table_shows_registry_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENFOOTAGE_ENABLED_SOURCES", "alpha,nope")
    monkeypatch.setattr(cli, "open_service", opener(make_scripted_provider("alpha", Script())))
    result = runner.invoke(cli.app, ["sources"])
    assert result.exit_code == 0
    assert "Unknown source 'nope'" in result.stdout


# --- search ------------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("providers")
def test_search_table() -> None:
    result = runner.invoke(cli.app, ["search", "apollo"])
    assert result.exit_code == 0, result.stderr
    assert "a1" in result.stdout
    assert "Apollo launch" in result.stdout
    assert "a2" not in result.stdout  # non-commercial: hidden by default
    assert "non_commercial=1" in result.stdout
    assert "unknown_license=1" in result.stdout


@pytest.mark.usefixtures("providers")
def test_search_json_equals_structured_content() -> None:
    result = runner.invoke(cli.app, ["search", "apollo", "--json"])
    assert result.exit_code == 0
    expected = asyncio.run(expected_service().search(SearchQuery.from_args(query="apollo")))
    assert json.loads(result.stdout) == expected.model_dump(mode="json")


@pytest.mark.usefixtures("providers")
def test_search_flags_map_to_query() -> None:
    args = [
        "search",
        "apollo",
        "--source",
        "alpha",
        "--all-licenses",
        "--include-unknown",
        "--min-confidence",
        "source-default",
        "--min-height",
        "720",
        "--min-duration",
        "1.5",
        "--max-duration",
        "60",
        "--strict-filters",
        "--limit",
        "2",
        "--json",
    ]
    captured: list[SearchQuery] = []
    original = FootageService.search

    async def spy(self: FootageService, q: SearchQuery) -> object:
        captured.append(q)
        return await original(self, q)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(FootageService, "search", spy)
        result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.stderr
    assert captured == [
        SearchQuery.from_args(
            query="apollo",
            sources=["alpha"],
            commercial_only=False,
            include_unknown=True,
            min_confidence="source-default",
            min_height=720,
            min_duration_s=1.5,
            max_duration_s=60.0,
            strict_filters=True,
            limit=2,
        )
    ]
    assert captured[0].min_confidence is Confidence.SOURCE_DEFAULT


@pytest.mark.usefixtures("providers")
def test_search_all_licenses_shows_tristate_and_next_cursor() -> None:
    result = runner.invoke(cli.app, ["search", "apollo", "--all-licenses", "--limit", "2"])
    assert result.exit_code == 0, result.stderr
    assert "a1" in result.stdout
    assert "--cursor" in result.stdout  # more results: the next-page hint is shown


@pytest.mark.usefixtures("providers")
def test_search_cursor_pages_through() -> None:
    first = json.loads(runner.invoke(cli.app, ["search", "apollo", "--all-licenses", "--limit", "2", "--json"]).stdout)
    assert first["next_cursor"]
    second = runner.invoke(cli.app, ["search", "apollo", "--all-licenses", "--limit", "2", "--cursor", first["next_cursor"], "--json"])
    assert second.exit_code == 0, second.stderr
    ids = [hit["clip_id"] for hit in first["hits"]] + [hit["clip_id"] for hit in json.loads(second.stdout)["hits"]]
    assert sorted(ids) == ["a1", "a2", "a3"]


@pytest.mark.usefixtures("providers")
def test_search_no_hits_and_warnings_in_table(monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing(self: FootageService, q: SearchQuery) -> object:
        from openfootage.models import SearchResult

        warning = ProviderError(ErrorCode.RATE_LIMITED, source="alpha").to_warning()
        return SearchResult(hits=(), next_cursor=None, warnings=(warning,))

    monkeypatch.setattr(FootageService, "search", failing)
    result = runner.invoke(cli.app, ["search", "apollo"])
    assert result.exit_code == 0
    assert "No results" in result.stdout
    assert "rate-limiting" in result.stdout
    assert "--cursor" not in result.stdout


@pytest.mark.usefixtures("providers")
def test_search_invalid_cursor_is_user_error() -> None:
    result = runner.invoke(cli.app, ["search", "apollo", "--cursor", "garbage"])
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "cursor is invalid" in result.stderr


@pytest.mark.usefixtures("providers")
def test_search_unknown_source_is_user_error() -> None:
    result = runner.invoke(cli.app, ["search", "apollo", "--source", "nope"])
    assert result.exit_code == 2
    assert "Unknown source 'nope'" in result.stderr


@pytest.mark.usefixtures("providers")
def test_search_invalid_argument_is_user_error() -> None:
    result = runner.invoke(cli.app, ["search", "apollo", "--limit", "500"])
    assert result.exit_code == 2
    assert "Invalid argument" in result.stderr
    assert "limit" in result.stderr


def test_bad_environment_is_user_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENFOOTAGE_SEARCH_DEADLINE_S", "-1")
    result = runner.invoke(cli.app, ["sources"])
    assert result.exit_code == 2
    assert "Invalid argument" in result.stderr
    assert "search_deadline_s" in result.stderr


# --- details -----------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("providers")
def test_details_table() -> None:
    result = runner.invoke(cli.app, ["details", "alpha", "a1"])
    assert result.exit_code == 0, result.stderr
    assert "Apollo launch" in result.stdout
    assert "CC-BY-4.0" in result.stdout
    assert "orig.mp4" in result.stdout


@pytest.mark.usefixtures("providers")
def test_details_json_equals_structured_content() -> None:
    result = runner.invoke(cli.app, ["details", "alpha", "a1", "--json"])
    assert result.exit_code == 0
    expected = asyncio.run(expected_service().details("alpha", "a1"))
    assert json.loads(result.stdout) == expected.model_dump(mode="json")


@pytest.mark.usefixtures("providers")
def test_details_unknown_commercial_use_shown_as_unknown() -> None:
    result = runner.invoke(cli.app, ["details", "alpha", "a3"])
    assert result.exit_code == 0
    assert "unknown" in result.stdout


@pytest.mark.usefixtures("providers")
def test_details_not_found_is_user_error() -> None:
    result = runner.invoke(cli.app, ["details", "alpha", "zzz"])
    assert result.exit_code == 2
    assert "was not found" in result.stderr


@pytest.mark.usefixtures("providers")
def test_disabled_source_is_user_error() -> None:
    result = runner.invoke(cli.app, ["details", "beta", "b1"])
    assert result.exit_code == 2
    assert "disabled" in result.stderr


@pytest.mark.usefixtures("providers")
def test_upstream_error_exits_one(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(self: FootageService, source: str, clip_id: str) -> object:
        raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=source, detail="HTTP 503")

    monkeypatch.setattr(FootageService, "details", boom)
    result = runner.invoke(cli.app, ["details", "alpha", "a1"])
    assert result.exit_code == 1
    assert "returned an error: HTTP 503" in result.stderr


@pytest.mark.usefixtures("providers")
def test_unexpected_exception_is_internal_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(self: FootageService, source: str, clip_id: str) -> object:
        raise RuntimeError("secret https://x.example/?api_key=abc")

    monkeypatch.setattr(FootageService, "details", boom)
    result = runner.invoke(cli.app, ["details", "alpha", "a1"])
    assert result.exit_code == 1
    assert "An internal error occurred" in result.stderr
    assert "abc" not in result.stdout


# --- download ----------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("providers")
def test_download_table_then_already_present(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    media = respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    first = runner.invoke(cli.app, ["download", "alpha", "a1", "--download-dir", str(tmp_path)])
    assert first.exit_code == 0, first.stderr
    assert "orig.mp4" in first.stdout
    assert ".license.json" in first.stdout
    second = runner.invoke(cli.app, ["download", "alpha", "a1", "--rendition", "orig.mp4", "--download-dir", str(tmp_path), "--json"])
    assert second.exit_code == 0, second.stderr
    data = json.loads(second.stdout)
    assert data["already_present"] is True
    assert Path(data["path"]).parent == tmp_path.resolve()
    assert media.call_count == 1


@pytest.mark.usefixtures("providers")
def test_download_json_equals_structured_content(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    result = runner.invoke(cli.app, ["download", "alpha", "a1", "--download-dir", str(tmp_path), "--json"])
    assert result.exit_code == 0, result.stderr
    expected = asyncio.run(expected_service().download("alpha", "a1", download_dir=tmp_path))
    assert expected.already_present
    assert json.loads(result.stdout) == expected.model_copy(update={"already_present": False}).model_dump(mode="json")


@pytest.mark.usefixtures("providers")
def test_download_max_bytes_is_passed(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    result = runner.invoke(cli.app, ["download", "alpha", "a1", "--download-dir", str(tmp_path), "--max-bytes", "10"])
    assert result.exit_code == 2
    assert "size limit of 10 bytes" in result.stderr


@pytest.mark.usefixtures("providers")
def test_download_unknown_rendition_is_user_error(tmp_path: Path) -> None:
    result = runner.invoke(cli.app, ["download", "alpha", "a1", "--rendition", "nope", "--download-dir", str(tmp_path)])
    assert result.exit_code == 2
    assert "Rendition 'nope'" in result.stderr


# --- serve -------------------------------------------------------------------------------------------------------


def test_serve_dispatches_to_stdio_server(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []
    fake = types.ModuleType("openfootage.server")

    def run(**kwargs: object) -> None:
        calls.append(kwargs)

    fake.run = run  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openfootage.server", fake)
    result = runner.invoke(cli.app, ["serve"])
    assert result.exit_code == 0, result.stderr
    assert calls == [{"transport": "stdio"}]
    assert result.stdout == ""


# --- error mapping -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "exit_code"),
    [
        (ErrorCode.INVALID_ARGUMENT, 2),
        (ErrorCode.INVALID_CURSOR, 2),
        (ErrorCode.UNKNOWN_SOURCE, 2),
        (ErrorCode.SOURCE_DISABLED, 2),
        (ErrorCode.MISSING_API_KEY, 2),
        (ErrorCode.API_KEY_REJECTED, 2),
        (ErrorCode.CLIP_NOT_FOUND, 2),
        (ErrorCode.RENDITION_NOT_FOUND, 2),
        (ErrorCode.DOWNLOAD_TOO_LARGE, 2),
        (ErrorCode.UPSTREAM_ERROR, 1),
        (ErrorCode.UPSTREAM_TIMEOUT, 1),
        (ErrorCode.RATE_LIMITED, 1),
        (ErrorCode.HOST_NOT_ALLOWED, 1),
        (ErrorCode.DOWNLOAD_BAD_CONTENT, 1),
        (ErrorCode.DOWNLOAD_FAILED, 1),
        (ErrorCode.INTERNAL, 1),
    ],
)
def test_exit_code_for(code: ErrorCode, exit_code: int) -> None:
    assert cli.exit_code_for(OpenFootageError(code)) == exit_code


@pytest.mark.usefixtures("providers")
def test_narrow_terminal_wraps_instead_of_truncating() -> None:
    result = CliRunner(env={"COLUMNS": "60"}).invoke(cli.app, ["sources"])
    assert result.exit_code == 0
    assert "…" not in result.stdout
    assert "OPENFOOTAGE_ENABLED_SOURCES" in result.stdout.replace("│", "").replace(" ", "").replace("\n", "")


def test_logging_goes_to_stderr_and_hides_httpx_urls(monkeypatch: pytest.MonkeyPatch) -> None:
    import logging

    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", [])
    cli._configure_logging("INFO")
    assert [type(h) for h in root.handlers] == [logging.StreamHandler]
    assert root.handlers[0].stream is sys.stderr  # type: ignore[attr-defined]
    assert logging.getLogger("openfootage").level == logging.INFO
    assert logging.getLogger("httpx").level == logging.WARNING
    logging.getLogger("openfootage").setLevel(logging.NOTSET)


def test_search_table_is_readable_at_80_columns(monkeypatch: pytest.MonkeyPatch) -> None:
    clip_id = "JPL-20231227-M2020f-0001-Perseverance_Rover_Zooms_in_on_Ancient_Mars_River"
    title = "Perseverance rover and Ingenuity helicopter first flight on Mars, Jezero crater, " * 2
    item = ScriptedItem(
        clip_id=clip_id, title=title[:120], duration_s=224.25736666666668, height=1080, confidence=Confidence.SOURCE_DEFAULT
    )
    provider = make_scripted_provider("internet_archive", Script(items=[item]))
    monkeypatch.setattr(cli, "open_service", opener(provider))
    result = CliRunner(env={"COLUMNS": "80"}).invoke(cli.app, ["search", "perseverance"])
    assert result.exit_code == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert max(len(line) for line in lines) <= 80
    first_column = "".join(line[: lines[0].index("title")].strip() for line in lines[2:])
    assert first_column == "internet_archive" + clip_id  # ids wrap but are never cut, so they stay copyable
    assert "3:44" in result.stdout
    assert "1080p" in result.stdout
    assert "224.257" not in result.stdout
    assert "…" in result.stdout  # the long title is shortened
    assert "source-default" in result.stdout
    assert "yes" in result.stdout


@pytest.mark.parametrize(("seconds", "text"), [(None, "-"), (0.4, "0:00"), (12.5, "0:13"), (224.257, "3:44"), (3725.0, "1:02:05")])
def test_duration_format(seconds: float | None, text: str) -> None:
    assert cli._duration(seconds) == text


# --- v0.3: media types -------------------------------------------------------------------------------------------

MIXED = frozenset({MediaType.VIDEO, MediaType.IMAGE})


def mixed_items() -> list[ScriptedItem]:
    return [
        ScriptedItem(clip_id="v1", title="Apollo launch film", duration_s=12.5, width=1920, height=1080),
        ScriptedItem(clip_id="i1", title="Apollo launch photo", media_type=MediaType.IMAGE, width=4000, height=3000),
        ScriptedItem(clip_id="i2", title="Apollo crew portrait", media_type=MediaType.IMAGE, width=1000, height=1500),
        ScriptedItem(clip_id="i3", title="Apollo render", media_type=MediaType.IMAGE, width=4000, height=3000, ai_generated=True),
    ]


@pytest.fixture
def mixed(monkeypatch: pytest.MonkeyPatch) -> Script:
    script = Script(items=mixed_items())
    monkeypatch.setattr(cli, "open_service", opener(make_scripted_provider("mix", script, media_types=MIXED)))
    return script


def search_ids(*args: str) -> list[str]:
    result = runner.invoke(cli.app, ["search", "apollo", "--json", *args])
    assert result.exit_code == 0, result.stderr
    return [hit["clip_id"] for hit in json.loads(result.stdout)["hits"]]


@pytest.mark.usefixtures("mixed")
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ((), ["v1"]),
        (("--type", "video"), ["v1"]),
        (("--type", "image"), ["i1", "i2"]),
        (("--type", "all"), ["i1", "v1", "i2"]),
        (("--type", "video", "--type", "image"), ["i1", "v1", "i2"]),
        (("--type", "image", "--allow-ai"), ["i1", "i2", "i3"]),
        (("--type", "image", "--min-width", "2000"), ["i1"]),
        (("--type", "image", "--orientation", "portrait"), ["i2"]),
    ],
)
def test_search_media_type_options(args: tuple[str, ...], expected: list[str]) -> None:
    assert search_ids(*args) == expected


@pytest.mark.usefixtures("mixed")
def test_search_rejects_unknown_type() -> None:
    result = runner.invoke(cli.app, ["search", "apollo", "--type", "audio"])
    assert result.exit_code == 2


@pytest.mark.usefixtures("mixed")
def test_search_table_shows_type_and_size_within_80_columns() -> None:
    result = CliRunner(env={"COLUMNS": "80"}).invoke(cli.app, ["search", "apollo", "--type", "all"])
    assert result.exit_code == 0, result.stderr
    lines = [line for line in result.stdout.splitlines() if line.strip()]
    assert max(len(line) for line in lines) <= 80
    assert "type" in lines[0]
    assert "vid" in result.stdout
    assert "img" in result.stdout
    assert "4000x3000" in result.stdout
    assert "1920x1080" in result.stdout
    assert "0:13" in result.stdout


@pytest.mark.usefixtures("mixed")
def test_sources_and_details_show_media_types() -> None:
    sources = runner.invoke(cli.app, ["sources"])
    assert sources.exit_code == 0
    assert "video, image" in sources.stdout
    details = runner.invoke(cli.app, ["details", "mix", "i1"])
    assert details.exit_code == 0, details.stderr
    assert "media_type" in details.stdout
    assert "image" in details.stdout
    assert "4000" in details.stdout


def _unflagged_coverr(respx_mock: respx.MockRouter) -> None:
    """Coverr answers a valid key, but no video carries the premium flag."""
    body = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "coverr" / "search_page.json").read_text(encoding="utf-8"))
    for hit in body["hits"]:
        hit.pop("is_premium", None)
    respx_mock.get(url__startswith="https://api.coverr.co/videos").respond(200, json=body)


def test_search_explains_a_source_hidden_for_missing_flags(respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> None:
    _unflagged_coverr(respx_mock)
    monkeypatch.setenv("OPENFOOTAGE_COVERR_API_KEY", "test-coverr-key")
    monkeypatch.setattr(cli, "open_service", opener(CoverrProvider))
    result = runner.invoke(cli.app, ["search", "apollo"])
    assert result.exit_code == 0
    assert "Warning (license_flag_missing): Source 'coverr'" in result.stdout
    payload = json.loads(runner.invoke(cli.app, ["search", "apollo", "--json"]).stdout)
    assert [w["code"] for w in payload["warnings"]] == ["license_flag_missing"]
