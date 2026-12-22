import json
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
import respx
from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import SecretStr

from mcp import Client
from openfootage import server
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.models import ClipDetails, DownloadResult, MediaType, SearchResult, SourcesResult
from openfootage.providers.coverr import CoverrProvider
from openfootage.server import configure_logging, run_stdio
from openfootage.service import FootageService
from tests.download_support import MP4_BODY
from tests.mcp.support import MEDIA_URL, alpha_script, make_server
from tests.providers.fake_provider import Script, ScriptedItem, make_scripted_provider


def text_of(result: CallToolResult) -> str:
    assert len(result.content) == 1
    block = result.content[0]
    assert isinstance(block, TextContent)
    return block.text


def message(code: ErrorCode, **context: str) -> str:
    return OpenFootageError(code, **context).model_message()


async def test_list_sources_returns_structured_sources() -> None:
    async with Client(make_server()) as client:
        result = await client.call_tool("list_sources", {})
    assert not result.is_error
    parsed = SourcesResult.model_validate_json(json.dumps(result.structured_content))
    assert [s.id for s in parsed.sources] == ["alpha"]
    assert parsed.sources[0].enabled is True
    assert json.loads(text_of(result)) == result.structured_content


async def test_search_happy_path_hides_non_commercial_and_unknown() -> None:
    async with Client(make_server()) as client:
        result = await client.call_tool("search_footage", {"query": "apollo"})
    assert not result.is_error
    parsed = SearchResult.model_validate_json(json.dumps(result.structured_content))
    assert [h.clip_id for h in parsed.hits] == ["a1"]
    assert parsed.hidden.non_commercial == 1
    assert parsed.hidden.unknown_license == 1
    assert parsed.schema_version == "2"


async def test_search_accepts_sources_as_json_list_and_filters() -> None:
    beta = make_scripted_provider("beta", Script(items=[ScriptedItem(clip_id="b1", title="Apollo beta")]))
    server = make_server(make_scripted_provider("alpha", alpha_script()), beta)
    async with Client(server) as client:
        result = await client.call_tool(
            "search_footage",
            {"query": "apollo", "sources": ["beta"], "commercial_only": False, "min_confidence": "unknown", "limit": 5},
        )
    assert not result.is_error
    parsed = SearchResult.model_validate_json(json.dumps(result.structured_content))
    assert {h.source for h in parsed.hits} == {"beta"}


async def test_search_include_unknown_shows_unknown_license() -> None:
    async with Client(make_server()) as client:
        result = await client.call_tool("search_footage", {"query": "apollo", "include_unknown": True})
    parsed = SearchResult.model_validate_json(json.dumps(result.structured_content))
    assert {h.clip_id for h in parsed.hits} == {"a1", "a2"}


async def test_search_cursor_continues() -> None:
    script = Script(items=[ScriptedItem(clip_id=f"c{i}", title=f"apollo {i}") for i in range(5)])
    async with Client(make_server(make_scripted_provider("alpha", script))) as client:
        first = await client.call_tool("search_footage", {"query": "apollo", "limit": 3})
        assert first.structured_content is not None
        cursor = first.structured_content["next_cursor"]
        assert isinstance(cursor, str)
        second = await client.call_tool("search_footage", {"query": "apollo", "limit": 3, "cursor": cursor})
    assert second.structured_content is not None
    seen = [h["clip_id"] for r in (first, second) for h in r.structured_content["hits"]]
    assert sorted(seen) == [f"c{i}" for i in range(5)]
    assert second.structured_content["next_cursor"] is None


async def test_search_invalid_cursor_is_tool_error() -> None:
    async with Client(make_server()) as client:
        result = await client.call_tool("search_footage", {"query": "apollo", "cursor": "not-a-cursor"})
    assert result.is_error
    assert message(ErrorCode.INVALID_CURSOR) in text_of(result)


async def test_search_unknown_source_is_tool_error() -> None:
    async with Client(make_server()) as client:
        result = await client.call_tool("search_footage", {"query": "apollo", "sources": ["nope"]})
    assert result.is_error
    assert message(ErrorCode.UNKNOWN_SOURCE, source="nope") in text_of(result)


async def test_search_invalid_argument_is_tool_error() -> None:
    async with Client(make_server()) as client:
        result = await client.call_tool("search_footage", {"query": "apollo", "limit": 0})
    assert result.is_error
    assert text_of(result).endswith("Invalid argument: limit: Input should be greater than or equal to 1")


async def test_search_negative_duration_is_invalid_argument() -> None:
    async with Client(make_server()) as client:
        result = await client.call_tool("search_footage", {"query": "apollo", "min_duration_s": -1})
    assert result.is_error
    assert "Invalid argument: min_duration_s" in text_of(result)


async def test_provider_failure_becomes_warning_not_error() -> None:
    def fail(_: object) -> Exception:
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source="beta", detail="HTTP 503")

    beta = make_scripted_provider("beta", Script(items=[ScriptedItem(clip_id="b1")], fail_with=fail))
    server = make_server(make_scripted_provider("alpha", alpha_script()), beta)
    async with Client(server) as client:
        result = await client.call_tool("search_footage", {"query": "apollo"})
    assert not result.is_error
    parsed = SearchResult.model_validate_json(json.dumps(result.structured_content))
    assert [h.clip_id for h in parsed.hits] == ["a1"]
    assert [(w.code, w.source) for w in parsed.warnings] == [(ErrorCode.UPSTREAM_ERROR, "beta")]


async def test_get_clip_details_happy_path() -> None:
    async with Client(make_server()) as client:
        result = await client.call_tool("get_clip_details", {"source": "alpha", "clip_id": "a1"})
    assert not result.is_error
    parsed = ClipDetails.model_validate_json(json.dumps(result.structured_content))
    assert parsed.clip.clip_id == "a1"
    assert [r.id for r in parsed.renditions] == ["a1.mp4"]


async def test_get_clip_details_not_found_and_unknown_source() -> None:
    async with Client(make_server()) as client:
        missing = await client.call_tool("get_clip_details", {"source": "alpha", "clip_id": "zzz"})
        unknown = await client.call_tool("get_clip_details", {"source": "nope", "clip_id": "a1"})
    assert missing.is_error
    assert message(ErrorCode.CLIP_NOT_FOUND, source="alpha", clip_id="zzz") in text_of(missing)
    assert unknown.is_error
    assert message(ErrorCode.UNKNOWN_SOURCE, source="nope") in text_of(unknown)


async def test_download_clip_writes_into_download_dir(tmp_path: Path, respx_mock: respx.MockRouter) -> None:
    respx_mock.get(MEDIA_URL).respond(200, content=MP4_BODY, headers={"Content-Type": "video/mp4"})
    async with Client(make_server(settings=Settings(download_dir=tmp_path))) as client:
        first = await client.call_tool("download_clip", {"source": "alpha", "clip_id": "a1"})
        second = await client.call_tool("download_clip", {"source": "alpha", "clip_id": "a1", "rendition": "a1.mp4"})
    assert not first.is_error
    parsed = DownloadResult.model_validate_json(json.dumps(first.structured_content))
    assert Path(parsed.path).parent == tmp_path.resolve()
    assert Path(parsed.path).read_bytes() == MP4_BODY
    assert Path(parsed.sidecar_path).is_file()
    assert parsed.already_present is False
    assert second.structured_content is not None
    assert second.structured_content["already_present"] is True


async def test_download_unknown_rendition_is_tool_error(tmp_path: Path) -> None:
    async with Client(make_server(settings=Settings(download_dir=tmp_path))) as client:
        result = await client.call_tool("download_clip", {"source": "alpha", "clip_id": "a1", "rendition": "nope.mp4"})
    assert result.is_error
    assert message(ErrorCode.RENDITION_NOT_FOUND, source="alpha", rendition="nope.mp4") in text_of(result)
    assert list(tmp_path.iterdir()) == []


async def test_unexpected_exception_is_internal_and_logged(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    async def boom(self: FootageService, source: str, clip_id: str) -> ClipDetails:
        raise RuntimeError("secret detail https://x.example/?key=abc")

    monkeypatch.setattr(FootageService, "details", boom)
    with caplog.at_level(logging.ERROR, logger="openfootage.server"):
        async with Client(make_server()) as client:
            result = await client.call_tool("get_clip_details", {"source": "alpha", "clip_id": "a1"})
    assert result.is_error
    assert message(ErrorCode.INTERNAL) in text_of(result)
    assert "secret detail" not in text_of(result)
    records = [r for r in caplog.records if r.name == "openfootage.server"]
    assert records
    assert records[0].exc_info is not None


async def test_tool_calls_write_nothing_to_stdout(capsys: pytest.CaptureFixture[str], restore_logging: None) -> None:
    configure_logging("DEBUG")
    async with Client(make_server()) as client:
        await client.call_tool("list_sources", {})
        await client.call_tool("search_footage", {"query": "apollo"})
        await client.call_tool("get_clip_details", {"source": "nope", "clip_id": "x"})
    assert capsys.readouterr().out == ""


@pytest.fixture
def restore_logging() -> Iterator[None]:
    root = logging.getLogger()
    saved = (root.level, list(root.handlers))
    saved_levels = {name: logging.getLogger(name).level for name in ("httpx", "httpcore")}
    yield
    root.setLevel(saved[0])
    root.handlers[:] = saved[1]
    for name, level in saved_levels.items():
        logging.getLogger(name).setLevel(level)


def test_configure_logging_writes_to_stderr_and_quiets_httpx(capsys: pytest.CaptureFixture[str], restore_logging: None) -> None:
    configure_logging("DEBUG")
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING
    assert logging.getLogger("httpcore").getEffectiveLevel() >= logging.WARNING
    logging.getLogger("httpx").info("HTTP Request: GET https://api.example/?api_key=sekrit")
    logging.getLogger("openfootage.test").info("fetching https://api.example/?api_key=sekrit")
    out, err = capsys.readouterr()
    assert out == ""
    assert "fetching https://api.example/?api_key=REDACTED" in err
    assert "sekrit" not in err


def test_configure_logging_respects_level(capsys: pytest.CaptureFixture[str], restore_logging: None) -> None:
    configure_logging("WARNING")
    logging.getLogger("openfootage.test").info("quiet")
    logging.getLogger("openfootage.test").warning("loud")
    err = capsys.readouterr().err
    assert "quiet" not in err
    assert "loud" in err


def test_run_stdio_configures_logging_and_runs_stdio(monkeypatch: pytest.MonkeyPatch, restore_logging: None) -> None:
    calls: list[str] = []
    monkeypatch.setattr(MCPServer, "run", lambda self, transport="stdio": calls.append(transport))
    run_stdio(Settings(log_level="INFO"))
    assert calls == ["stdio"]
    assert logging.getLogger().level == logging.INFO
    assert logging.getLogger("httpx").level == logging.WARNING


def test_run_delegates_to_run_stdio(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Settings | None] = []
    monkeypatch.setattr(server, "run_stdio", lambda settings=None: seen.append(settings))
    server.run(transport="stdio")
    assert seen == [None]
    with pytest.raises(ValueError, match="unsupported transport"):
        server.run(transport="http")  # type: ignore[arg-type]


# --- v0.3: media types -------------------------------------------------------------------------------------------


def mixed_server() -> MCPServer[FootageService]:
    items = [
        ScriptedItem(clip_id="v1", title="Apollo launch film", duration_s=12.5),
        ScriptedItem(clip_id="i1", title="Apollo launch photo", media_type=MediaType.IMAGE, width=4000, height=3000),
        ScriptedItem(clip_id="i2", title="Apollo crew", media_type=MediaType.IMAGE, width=1000, height=1500, ai_generated=True),
    ]
    both = frozenset({MediaType.VIDEO, MediaType.IMAGE})
    return make_server(make_scripted_provider("mix", Script(items=items), media_types=both))


async def test_tool_names_are_unchanged() -> None:
    async with Client(mixed_server()) as client:
        tools = await client.list_tools()
    assert [tool.name for tool in tools.tools] == ["list_sources", "search_footage", "get_clip_details", "download_clip"]


async def test_search_images_and_image_filters() -> None:
    async with Client(mixed_server()) as client:
        default = await client.call_tool("search_footage", {"query": "apollo"})
        images = await client.call_tool("search_footage", {"query": "apollo", "media_types": ["image"], "exclude_ai_generated": False})
        wide = await client.call_tool("search_footage", {"query": "apollo", "media_types": ["video", "image"], "min_width": 2000})
        portrait = await client.call_tool(
            "search_footage", {"query": "apollo", "media_types": ["image"], "orientation": "portrait", "exclude_ai_generated": False}
        )

    def ids(result: CallToolResult) -> list[str]:
        parsed = SearchResult.model_validate_json(json.dumps(result.structured_content))
        return [hit.clip_id for hit in parsed.hits]

    assert ids(default) == ["v1"]
    assert ids(images) == ["i1", "i2"]
    assert ids(wide) == ["i1", "v1"]  # v1's width is unknown: shown, flagged in unverified_filters
    assert ids(portrait) == ["i2"]
    hit = SearchResult.model_validate_json(json.dumps(images.structured_content)).hits[0]
    assert (hit.media_type, hit.width, hit.height, hit.duration_s) == (MediaType.IMAGE, 4000, 3000, None)


@pytest.mark.parametrize("media_types", [[], ["audio"], ["image", "image"]])
async def test_search_invalid_media_types_is_tool_error(media_types: list[str]) -> None:
    async with Client(mixed_server()) as client:
        result = await client.call_tool("search_footage", {"query": "apollo", "media_types": media_types})
    assert result.is_error
    assert "media_types" in text_of(result)  # schema validation (unknown value) or ours (empty, repeated)


async def test_list_sources_reports_media_types() -> None:
    async with Client(mixed_server()) as client:
        result = await client.call_tool("list_sources", {})
    parsed = SourcesResult.model_validate_json(json.dumps(result.structured_content))
    assert parsed.sources[0].media_types == (MediaType.VIDEO, MediaType.IMAGE)


def _unflagged_coverr(respx_mock: respx.MockRouter) -> Settings:
    """Coverr answers a valid key, but no video carries the premium flag."""
    body = json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "coverr" / "search_page.json").read_text(encoding="utf-8"))
    for hit in body["hits"]:
        hit.pop("is_premium", None)
    respx_mock.get(url__startswith="https://api.coverr.co/videos").respond(200, json=body)
    return Settings(coverr_api_key=SecretStr("test-coverr-key"))


@pytest.mark.parametrize("commercial_only", [True, False])
async def test_search_explains_a_source_hidden_for_missing_flags(respx_mock: respx.MockRouter, commercial_only: bool) -> None:
    settings = _unflagged_coverr(respx_mock)
    async with Client(make_server(CoverrProvider, settings=settings)) as client:
        result = await client.call_tool("search_footage", {"query": "apollo", "commercial_only": commercial_only})
    parsed = SearchResult.model_validate_json(json.dumps(result.structured_content))
    assert parsed.hits == ()
    assert parsed.hidden.filtered > 0
    assert [(w.code, w.source) for w in parsed.warnings] == [(ErrorCode.LICENSE_FLAG_MISSING, "coverr")]
