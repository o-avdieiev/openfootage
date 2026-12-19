import asyncio
import base64
import json
import re
from collections.abc import Iterable
from importlib.metadata import EntryPoint
from pathlib import Path

import httpx
import pytest
import respx

from openfootage.cache import TTLCache
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, create_client
from openfootage.models import Confidence, HiddenCounts, Origin, Rendition, SearchQuery, SearchResult
from openfootage.providers.base import ProviderFactory, ProviderSearch
from openfootage.registry import Registry
from openfootage.service import FootageService
from tests.providers.fake_provider import API, FakeProvider, Script, ScriptedItem, make_scripted_provider
from tests.providers.stub_provider import make_stub_provider

SRC = Path(__file__).resolve().parents[2] / "src" / "openfootage"


def no_eps() -> Iterable[EntryPoint]:
    return ()


async def _no_sleep(_: float) -> None:
    return None


def make_service(*providers: ProviderFactory, settings: Settings | None = None, cache: bool = False) -> FootageService:
    settings = settings or Settings()
    store: TTLCache[str, bytes] | None = TTLCache(ttl_s=600, max_bytes=1_000_000, size_of=len) if cache else None
    http = HttpClient(create_client(settings), cache=store, sleep=_no_sleep)
    registry = Registry.load(http, settings, builtins=providers, entry_points=no_eps)
    return FootageService(registry, http, settings)


def items(prefix: str, count: int, **kwargs: object) -> list[ScriptedItem]:
    return [ScriptedItem(clip_id=f"{prefix}{i}", **kwargs) for i in range(count)]  # type: ignore[arg-type]


def q(**overrides: object) -> SearchQuery:
    return SearchQuery.from_args(**{"query": "apollo", **overrides})


def decoded(token: str | None) -> dict[str, dict[str, object]]:
    assert token is not None
    raw = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    providers: dict[str, dict[str, object]] = raw["p"]
    return providers


async def walk(service: FootageService, query: SearchQuery, max_pages: int = 50) -> tuple[list[SearchResult], list[str]]:
    results: list[SearchResult] = []
    cursors: list[str] = []
    cursor: str | None = None
    for _ in range(max_pages):
        result = await service.search(query.model_copy(update={"cursor": cursor}))
        results.append(result)
        if result.next_cursor is None:
            return results, cursors
        assert result.next_cursor not in cursors, "cursor repeated a state"
        cursors.append(result.next_cursor)
        cursor = result.next_cursor
    raise AssertionError("cursor walk did not terminate")


def ids(results: Iterable[SearchResult]) -> list[str]:
    return [f"{hit.source}:{hit.clip_id}" for result in results for hit in result.hits]


# --- basic searches ----------------------------------------------------------------------------------------------


async def test_single_provider_happy_path() -> None:
    service = make_service(make_scripted_provider("alpha", Script(items=items("a", 3))))
    result = await service.search(q())
    assert [hit.clip_id for hit in result.hits] == ["a0", "a1", "a2"]
    assert result.next_cursor is None
    assert result.warnings == ()
    assert result.hidden == HiddenCounts()
    assert result.hits[0].origin is Origin.BUILTIN


async def test_three_providers_merged() -> None:
    service = make_service(*(make_scripted_provider(name, Script(items=items(name[0], 2))) for name in ("alpha", "beta", "gamma")))
    result = await service.search(q())
    assert ids([result]) == ["alpha:a0", "beta:b0", "gamma:g0", "alpha:a1", "beta:b1", "gamma:g1"]


async def test_limit_and_page_size() -> None:
    alpha = Script(items=items("a", 30))
    service = make_service(make_scripted_provider("alpha", alpha, max_page_size=4))
    result = await service.search(q(limit=10))
    assert len(result.hits) == 4
    assert alpha.calls[0].size == 4
    assert decoded(result.next_cursor)["alpha"]["off"] == 4


async def test_provider_raising_gives_warning_and_others_return() -> None:
    def boom(_: ProviderSearch) -> Exception:
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source="beta", detail="HTTP 500")

    service = make_service(
        make_scripted_provider("alpha", Script(items=items("a", 2))),
        make_scripted_provider("beta", Script(items=items("b", 2), fail_with=boom)),
    )
    result = await service.search(q())
    assert ids([result]) == ["alpha:a0", "alpha:a1"]
    [warning] = result.warnings
    assert (warning.code, warning.source) == (ErrorCode.UPSTREAM_ERROR, "beta")
    assert decoded(result.next_cursor)["beta"] == {"off": 0, "done": False, "fails": 1, "native": None}


async def test_unexpected_exception_reports_class_name_only() -> None:
    def boom(_: ProviderSearch) -> Exception:
        return KeyError("https://secret.example/?token=abc")

    service = make_service(make_scripted_provider("alpha", Script(items=items("a", 2), fail_with=boom)))
    [warning] = (await service.search(q())).warnings
    assert warning.code is ErrorCode.UPSTREAM_ERROR
    assert "KeyError" in warning.message
    assert "secret" not in warning.message


async def test_error_without_source_gets_source_filled_in() -> None:
    def boom(_: ProviderSearch) -> Exception:
        return OpenFootageError(ErrorCode.RATE_LIMITED)

    service = make_service(make_scripted_provider("alpha", Script(items=items("a", 2), fail_with=boom)))
    [warning] = (await service.search(q())).warnings
    assert warning.source == "alpha"


async def test_provider_search_is_bounded_by_search_deadline_not_request_timeout() -> None:
    # A search may need two pages and retries, each with the per-request timeout: only the overall deadline bounds it.
    service = make_service(
        make_scripted_provider("alpha", Script(items=items("a", 2))),
        make_scripted_provider("slow", Script(items=items("s", 2), delay_s=0.2)),
        settings=Settings(provider_timeout_s=0.05, search_deadline_s=5),
    )
    result = await service.search(q())
    assert sorted(ids([result])) == ["alpha:a0", "alpha:a1", "slow:s0", "slow:s1"]
    assert result.warnings == ()


async def test_provider_timeout_keeps_offset() -> None:
    def timeout(request: ProviderSearch) -> Exception | None:
        return TimeoutError()

    service = make_service(
        make_scripted_provider("alpha", Script(items=items("a", 2))),
        make_scripted_provider("slow", Script(items=items("s", 2), fail_with=timeout)),
        settings=Settings(provider_timeout_s=0.05),
    )
    result = await service.search(q())
    assert ids([result]) == ["alpha:a0", "alpha:a1"]
    [warning] = result.warnings
    assert (warning.code, warning.source) == (ErrorCode.UPSTREAM_TIMEOUT, "slow")
    assert decoded(result.next_cursor)["slow"]["off"] == 0


async def test_overall_deadline_returns_partial_results() -> None:
    service = make_service(
        make_scripted_provider("alpha", Script(items=items("a", 2))),
        make_scripted_provider("slow", Script(items=items("s", 2), delay_s=2.0)),
        settings=Settings(provider_timeout_s=10, search_deadline_s=0.1),
    )
    result = await service.search(q())
    assert ids([result]) == ["alpha:a0", "alpha:a1"]
    [warning] = result.warnings
    assert (warning.code, warning.source) == (ErrorCode.DEADLINE_EXCEEDED, "slow")


async def test_http_200_error_from_fake_is_a_warning_not_empty(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(f"{API}/search").respond(200, json={"error": {"code": "busy"}})
    service = make_service(FakeProvider, make_scripted_provider("alpha", Script(items=items("a", 1))))
    result = await service.search(q())
    assert ids([result]) == ["alpha:a0"]
    [warning] = result.warnings
    assert (warning.code, warning.source) == (ErrorCode.UPSTREAM_ERROR, "fake")


async def test_repeated_search_hits_native_cache(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(f"{API}/search").respond(
        200, json={"results": [{"id": "c1", "title": "T", "license": "cc-zero"}], "has_more": False}
    )
    service = make_service(FakeProvider, cache=True)
    first = await service.search(q())
    second = await service.search(q())
    assert first == second
    assert route.call_count == 1


async def test_deep_paging_warning_is_passed_through(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(f"{API}/search").respond(400, json={"error": "offset too deep"})
    service = make_service(FakeProvider)
    result = await service.search(q())
    assert result.next_cursor is None
    assert [w.code for w in result.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]


async def test_offset_at_max_offset_is_done_without_calling() -> None:
    alpha = Script(items=items("a", 30))
    factory = make_scripted_provider("alpha", alpha)
    service = make_service(factory)
    sources = ("alpha",)
    from openfootage import cursor

    state = cursor.initial_state(q(), sources)
    state = state.model_copy(update={"p": {"alpha": cursor.ProviderCursor(off=10_000)}})
    result = await service.search(q(cursor=cursor.encode(state)))
    assert alpha.calls == []
    assert result.next_cursor is None
    assert [w.code for w in result.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]


async def test_window_is_clamped_to_max_offset() -> None:
    alpha = Script(items=items("a", 30))
    service = make_service(make_scripted_provider("alpha", alpha))
    from openfootage import cursor

    state = cursor.initial_state(q(), ("alpha",)).model_copy(update={"p": {"alpha": cursor.ProviderCursor(off=9_995)}})
    await service.search(q(cursor=cursor.encode(state)))
    assert alpha.calls[0].size == 5


async def test_provider_without_max_offset_is_not_clamped() -> None:
    alpha = Script(items=items("a", 30))
    service = make_service(make_scripted_provider("alpha", alpha, max_offset=None))
    result = await service.search(q(limit=5))
    assert alpha.calls[0].size == 5
    assert decoded(result.next_cursor)["alpha"]["off"] == 5


# --- cursor walks ------------------------------------------------------------------------------------------------


async def test_cursor_walk_has_no_duplicates_and_no_gaps() -> None:
    service = make_service(
        make_scripted_provider("alpha", Script(items=items("a", 9))),
        make_scripted_provider("beta", Script(items=items("b", 5))),
    )
    results, _ = await walk(service, q(limit=5))
    assert len(results) == 3
    seen = ids(results)
    assert len(seen) == len(set(seen)) == 14
    assert {s for s in seen if s.startswith("alpha")} == {f"alpha:a{i}" for i in range(9)}


async def test_fully_hidden_window_still_advances() -> None:
    script = Script(items=[*items("nc", 5, commercial=False), *items("ok", 2)])
    service = make_service(make_scripted_provider("alpha", script, max_page_size=5))
    first = await service.search(q(limit=5))
    assert first.hits == ()
    assert first.hidden == HiddenCounts(non_commercial=5)
    assert decoded(first.next_cursor)["alpha"]["off"] == 5
    second = await service.search(q(limit=5, cursor=first.next_cursor))
    assert [hit.clip_id for hit in second.hits] == ["ok0", "ok1"]
    assert second.hidden == HiddenCounts()


async def test_dropped_items_walk_terminates_without_repeating() -> None:
    script = Script(items=[ScriptedItem(clip_id=f"x{i}", dropped=i % 3 == 1) for i in range(20)])
    service = make_service(make_scripted_provider("alpha", script))
    results, _cursors = await walk(service, q(limit=4))
    seen = ids(results)
    assert len(seen) == len(set(seen))
    assert sum(r.hidden.filtered for r in results) >= 1


async def test_dropped_items_consume_whole_window_and_count_filtered() -> None:
    script = Script(items=[ScriptedItem(clip_id="a"), ScriptedItem(clip_id="b", dropped=True), *items("c", 5)])
    service = make_service(make_scripted_provider("alpha", script, max_page_size=4))
    result = await service.search(q(limit=4))
    assert [hit.clip_id for hit in result.hits] == ["a", "c0", "c1"]
    assert result.hidden.filtered == 1
    assert decoded(result.next_cursor)["alpha"]["off"] == 4
    assert [(w.code, w.source) for w in result.warnings] == [(ErrorCode.UPSTREAM_ERROR, "alpha")]
    assert "1 of 4 records" in result.warnings[0].message


async def test_dropped_items_warn_about_skipped_visible_clips() -> None:
    script = Script(items=[ScriptedItem(clip_id="a"), ScriptedItem(clip_id="b", dropped=True), *items("c", 5)])
    other = make_scripted_provider("able", Script(items=items("x", 5)))  # sorts first on rank ties
    service = make_service(make_scripted_provider("alpha", script, max_page_size=4), other)
    result = await service.search(q(limit=3))
    assert "c0" not in [hit.clip_id for hit in result.hits]
    assert decoded(result.next_cursor)["alpha"]["off"] == 3
    (warning,) = result.warnings
    assert warning.source == "alpha"
    assert "1 visible result in the same page were skipped" in warning.message


async def test_empty_non_exhausted_page_is_done_with_warning() -> None:
    script = Script(items=items("a", 20), empty_progress_at=5)
    service = make_service(make_scripted_provider("alpha", script))
    results, _ = await walk(service, q(limit=5))
    assert len(results) == 2
    assert results[-1].next_cursor is None
    assert [(w.code, w.source) for w in results[-1].warnings] == [(ErrorCode.UPSTREAM_ERROR, "alpha")]


async def test_only_failing_provider_left_gives_up_after_two_pages() -> None:
    def boom(request: ProviderSearch) -> Exception | None:
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source="beta", detail="down") if request.offset >= 2 else None

    service = make_service(make_scripted_provider("beta", Script(items=items("b", 10), fail_with=boom)))
    first = await service.search(q(limit=2))
    assert len(first.hits) == 2
    second = await service.search(q(limit=2, cursor=first.next_cursor))
    assert second.next_cursor is not None
    third = await service.search(q(limit=2, cursor=second.next_cursor))
    assert third.next_cursor is None
    assert {w.code for w in third.warnings} == {ErrorCode.UPSTREAM_ERROR, ErrorCode.SOURCE_GAVE_UP}


async def test_failure_then_success_resets_counter() -> None:
    attempts = {"n": 0}

    def flaky(_: ProviderSearch) -> Exception | None:
        attempts["n"] += 1
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source="alpha") if attempts["n"] == 1 else None

    service = make_service(make_scripted_provider("alpha", Script(items=items("a", 10), fail_with=flaky)))
    first = await service.search(q(limit=2))
    assert decoded(first.next_cursor)["alpha"]["fails"] == 1
    second = await service.search(q(limit=2, cursor=first.next_cursor))
    assert decoded(second.next_cursor)["alpha"] == {"off": 2, "done": False, "fails": 0, "native": None}


async def test_invalid_cursor_for_mismatched_query_and_tampered_sources() -> None:
    service = make_service(
        make_scripted_provider("alpha", Script(items=items("a", 10))), make_scripted_provider("beta", Script(items=items("b", 10)))
    )
    first = await service.search(q(limit=2))
    with pytest.raises(OpenFootageError) as exc:
        await service.search(q(query="other", limit=2, cursor=first.next_cursor))
    assert exc.value.code is ErrorCode.INVALID_CURSOR
    with pytest.raises(OpenFootageError) as exc:
        await service.search(q(limit=2, sources=["alpha"], cursor=first.next_cursor))
    assert exc.value.code is ErrorCode.INVALID_CURSOR


async def test_next_cursor_none_when_all_done() -> None:
    service = make_service(make_scripted_provider("alpha", Script(items=items("a", 3))))
    assert (await service.search(q(limit=10))).next_cursor is None


async def test_hidden_counts_exact_per_page() -> None:
    script = Script(
        items=[
            ScriptedItem(clip_id="v0", duration_s=10.0),
            ScriptedItem(clip_id="nc", commercial=False),
            ScriptedItem(clip_id="unk", commercial=None),
            ScriptedItem(clip_id="low", confidence=Confidence.INFERRED, duration_s=10.0),
            ScriptedItem(clip_id="bad", unusable=True),
            ScriptedItem(clip_id="short", duration_s=1.0),
            ScriptedItem(clip_id="nodur"),
            ScriptedItem(clip_id="v1", duration_s=10.0),
            ScriptedItem(clip_id="v2", duration_s=10.0),
        ]
    )
    service = make_service(make_scripted_provider("alpha", script))
    query = q(limit=10, min_confidence="explicit-per-item", min_duration_s=5, strict_filters=True)
    result = await service.search(query)
    assert [hit.clip_id for hit in result.hits] == ["v0", "v1", "v2"]
    assert result.hidden == HiddenCounts(non_commercial=1, unknown_license=1, low_confidence=1, filtered=2, unverified=1)
    assert result.next_cursor is None


async def test_hidden_counts_split_across_pages_add_up() -> None:
    script = Script(items=[ScriptedItem(clip_id=f"i{i}", commercial=(i % 3 != 0)) for i in range(12)])
    service = make_service(make_scripted_provider("alpha", script))
    results, _ = await walk(service, q(limit=3))
    assert sum((r.hidden for r in results), HiddenCounts()) == HiddenCounts(non_commercial=4)
    assert len(ids(results)) == 8


async def test_hidden_counts_only_consumed_items() -> None:
    alpha = Script(items=[ScriptedItem(clip_id="a0"), ScriptedItem(clip_id="a1"), ScriptedItem(clip_id="anc", commercial=False)])
    beta = Script(items=items("b", 3))
    service = make_service(make_scripted_provider("alpha", alpha), make_scripted_provider("beta", beta))
    first = await service.search(q(limit=2))
    assert ids([first]) == ["alpha:a0", "beta:b0"]
    assert first.hidden == HiddenCounts()
    results, _ = await walk(service, q(limit=2))
    assert sum((r.hidden for r in results), HiddenCounts()) == HiddenCounts(non_commercial=1)
    assert sorted(ids(results)) == ["alpha:a0", "alpha:a1", "beta:b0", "beta:b1", "beta:b2"]


async def test_duplicates_are_counted_and_consumed() -> None:
    alpha = Script(items=[ScriptedItem(clip_id="a0", title="Moon walk", duration_s=10.0)])
    beta = Script(items=[ScriptedItem(clip_id="b0", title="moon WALK", duration_s=10.4, confidence=Confidence.UPLOADER_ASSERTED)])
    service = make_service(make_scripted_provider("alpha", alpha), make_scripted_provider("beta", beta))
    result = await service.search(q())
    assert ids([result]) == ["alpha:a0"]
    assert result.hidden == HiddenCounts(duplicates=1)
    assert result.next_cursor is None


async def test_unverified_filters_reported_on_hits() -> None:
    service = make_service(make_scripted_provider("alpha", Script(items=items("a", 1))))
    [hit] = (await service.search(q(min_height=720))).hits
    assert [f.value for f in hit.unverified_filters] == ["min_height"]


# --- sources and details -----------------------------------------------------------------------------------------


async def test_disabled_source_requested() -> None:
    service = make_service(make_stub_provider("stub"), make_scripted_provider("alpha", Script(items=items("a", 1))))
    with pytest.raises(OpenFootageError) as exc:
        await service.search(q(sources=["stub"]))
    assert exc.value.code is ErrorCode.SOURCE_DISABLED
    rows = (await service.list_sources()).sources
    assert {row.id for row in rows} == {"stub", "alpha"}


async def test_no_enabled_sources_returns_empty_result() -> None:
    optin = make_scripted_provider("optin", Script(items=items("o", 1)), default_enabled=False)
    result = await make_service(make_stub_provider("stub_a"), make_stub_provider("stub_b"), optin).search(q())
    assert result.hits == ()
    assert result.next_cursor is None


async def test_details_validates_clip_id() -> None:
    renditions = (Rendition(id="hd", url="https://media.scripted.example/a0.mp4", container="mp4"),)
    service = make_service(make_scripted_provider("alpha", Script(items=items("a", 2), renditions=renditions)))
    details = await service.details("alpha", "a1")
    assert details.clip.clip_id == "a1"
    assert details.renditions == renditions
    with pytest.raises(OpenFootageError) as exc:
        await service.details("alpha", "../etc")
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT
    with pytest.raises(OpenFootageError) as exc:
        await service.details("nope", "a1")
    assert exc.value.code is ErrorCode.UNKNOWN_SOURCE


async def test_details_timeout() -> None:
    class Slow:
        info = make_scripted_provider("slow", Script()).info  # type: ignore[attr-defined]

        def __init__(self, http: HttpClient, settings: Settings) -> None:
            pass

        async def search(self, request: ProviderSearch) -> object:
            raise NotImplementedError

        async def details(self, clip_id: str) -> object:
            await asyncio.sleep(5)
            raise NotImplementedError

        async def resolve_download(self, clip_id: str, rendition: str) -> object:
            raise NotImplementedError

    service = make_service(Slow, settings=Settings(search_deadline_s=0.05))  # type: ignore[arg-type]
    with pytest.raises(OpenFootageError) as exc:
        await service.details("slow", "a1")
    assert exc.value.code is ErrorCode.UPSTREAM_TIMEOUT


async def test_external_origin_is_applied_to_hits() -> None:
    settings = Settings()
    http = HttpClient(create_client(settings))

    class EP:
        name = "ext"

        def load(self) -> object:
            return make_scripted_provider("ext", Script(items=items("e", 1)))

    registry = Registry.load(http, settings, builtins=(), entry_points=lambda: [EP()])  # type: ignore[list-item]
    service = FootageService(registry, http, settings)
    [hit] = (await service.search(q())).hits
    assert hit.origin is Origin.EXTERNAL
    assert (await service.details("ext", "e0")).clip.origin is Origin.EXTERNAL


async def test_open_owns_client_and_cache(respx_mock: respx.MockRouter) -> None:
    async with FootageService.open(Settings()) as service:
        sources = await service.list_sources()
        assert {row.id for row in sources.sources} >= {"nasa", "commons", "internet_archive", "loc"}
        client = service.http.client
        assert not client.is_closed
    assert client.is_closed


def test_service_never_names_providers() -> None:
    pattern = re.compile(r"\b(nasa|commons|internet_archive|loc)\b", re.IGNORECASE)
    for name in ("service.py", "ranking.py", "cursor.py"):
        text = (SRC / name).read_text(encoding="utf-8")
        assert not pattern.search(text), (name, pattern.search(text))


def test_httpx_is_not_used_directly_in_service() -> None:
    assert "httpx" not in (SRC / "service.py").read_text(encoding="utf-8")
    assert httpx.__name__ == "httpx"
