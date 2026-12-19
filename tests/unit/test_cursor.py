import base64
import json

import pytest

from openfootage import cursor as C
from openfootage.cursor import Advance, CursorState, Failure, ProviderCursor, Success
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.models import SearchQuery

SOURCES = ("commons", "nasa")
MAX_OFFSETS: dict[str, int | None] = {"commons": 10_000, "nasa": None}


def q(**overrides: object) -> SearchQuery:
    return SearchQuery.from_args(**{"query": "Apollo 11 launch", **overrides})


def state(**providers: ProviderCursor) -> CursorState:
    return CursorState(v=1, qh=C.query_hash(q(), SOURCES), p=providers)


def raw_token(payload: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")


def decode(token: str, sources: tuple[str, ...] = SOURCES) -> CursorState:
    return C.decode(token, expected_qh=C.query_hash(q(), SOURCES), sources=sources, max_offsets=MAX_OFFSETS)


def invalid(token: str, sources: tuple[str, ...] = SOURCES) -> None:
    with pytest.raises(OpenFootageError) as exc:
        decode(token, sources)
    assert exc.value.code is ErrorCode.INVALID_CURSOR


# --- query hash --------------------------------------------------------------------------------------------------


def test_normalise_query() -> None:
    assert C.normalise_query("  Apollo\t 11\n LAUNCH ") == "apollo 11 launch"
    assert C.normalise_query("Cafe\u0301") == C.normalise_query("Café")


def test_qh_stable_across_whitespace_case_and_source_order() -> None:
    a = C.query_hash(q(), ["nasa", "commons"])
    assert a == C.query_hash(q(query="  apollo   11 LAUNCH"), ["commons", "nasa"])
    assert len(a) == 16
    assert int(a, 16) >= 0


def test_qh_ignores_limit_and_cursor() -> None:
    assert C.query_hash(q(), SOURCES) == C.query_hash(q(limit=50, cursor="abc"), SOURCES)


@pytest.mark.parametrize(
    "change",
    [
        {"query": "apollo 12 launch"},
        {"commercial_only": False},
        {"include_unknown": True},
        {"min_confidence": "explicit-per-item"},
        {"min_height": 720},
        {"min_duration_s": 5},
        {"max_duration_s": 60},
        {"strict_filters": True},
    ],
)
def test_qh_changes_with_each_filter_and_license_parameter(change: dict[str, object]) -> None:
    assert C.query_hash(q(), SOURCES) != C.query_hash(q(**change), SOURCES)


def test_qh_changes_with_sources() -> None:
    assert C.query_hash(q(), SOURCES) != C.query_hash(q(), ["nasa"])


# --- encode / decode ---------------------------------------------------------------------------------------------


def test_initial_state() -> None:
    s = C.initial_state(q(), ["nasa", "commons"])
    assert s.p == {"nasa": ProviderCursor(off=0), "commons": ProviderCursor(off=0)}
    assert s.qh == C.query_hash(q(), SOURCES)


def test_round_trip() -> None:
    s = state(commons=ProviderCursor(off=13, fails=1), nasa=ProviderCursor(off=20, done=True, native="tok"))
    token = C.encode(s)
    assert token is not None
    assert "=" not in token
    assert decode(token) == s


def test_encode_returns_none_when_all_done() -> None:
    assert C.encode(state(commons=ProviderCursor(off=3, done=True), nasa=ProviderCursor(off=0, done=True))) is None


def test_decode_rejects_bad_base64() -> None:
    invalid("@@@not base64@@@")
    invalid("a")


def test_decode_rejects_non_json() -> None:
    invalid(base64.urlsafe_b64encode(b"\xff\xfe not json").decode())


def test_decode_rejects_unknown_version() -> None:
    s = state(commons=ProviderCursor(off=0), nasa=ProviderCursor(off=0))
    invalid(raw_token({**s.model_dump(mode="json"), "v": 2}))


def test_decode_rejects_wrong_qh() -> None:
    s = CursorState(v=1, qh=C.query_hash(q(query="other"), SOURCES), p={"commons": ProviderCursor(off=0), "nasa": ProviderCursor(off=0)})
    token = C.encode(s)
    assert token is not None
    invalid(token)


def test_decode_rejects_provider_set_mismatch() -> None:
    missing = C.encode(state(nasa=ProviderCursor(off=0)))
    extra = C.encode(state(commons=ProviderCursor(off=0), nasa=ProviderCursor(off=0), loc=ProviderCursor(off=0)))
    assert missing is not None
    assert extra is not None
    invalid(missing)
    invalid(extra)


def test_decode_rejects_off_beyond_max_offset() -> None:
    ok = C.encode(state(commons=ProviderCursor(off=10_000), nasa=ProviderCursor(off=999_999)))
    assert ok is not None
    decode(ok)
    beyond = C.encode(state(commons=ProviderCursor(off=10_001), nasa=ProviderCursor(off=0)))
    assert beyond is not None
    invalid(beyond)


def test_decode_rejects_oversize_token() -> None:
    s = state(commons=ProviderCursor(off=0, native="x" * 500), nasa=ProviderCursor(off=0, native="y" * 500))
    payload = s.model_dump(mode="json")
    payload["p"].update({f"pad{i}": {"off": 0} for i in range(60)})
    invalid(raw_token(payload))
    invalid("A" * 5000)


def test_decode_rejects_negative_off_too_many_fails_and_extra_keys() -> None:
    base = state(commons=ProviderCursor(off=0), nasa=ProviderCursor(off=0)).model_dump(mode="json")
    for bad in ({"off": -1}, {"off": 0, "fails": 3}, {"off": 0, "extra": 1}, {"off": "1"}):
        invalid(raw_token({**base, "p": {"commons": bad, "nasa": {"off": 0}}}))
    invalid(raw_token({**base, "extra": True}))


def test_tampered_fails_at_max_decodes_as_done_and_never_grows() -> None:
    base = state(commons=ProviderCursor(off=0), nasa=ProviderCursor(off=0)).model_dump(mode="json")
    token = raw_token({**base, "p": {"commons": {"off": 4, "done": False, "fails": 2}, "nasa": {"off": 0}}})
    decoded = decode(token)
    assert decoded.p["commons"] == ProviderCursor(off=4, done=True, fails=2)
    # A done provider is never asked again, so advance() leaves it untouched even if a caller reports a failure.
    result = C.advance(decoded, {"commons": Failure(), "nasa": Failure()})
    assert result.state.p["commons"].fails == 2
    assert result.gave_up == ()


# --- consumed_prefix ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("flags", "expected"),
    [([True, True, True], 3), ([False, False], 0), ([True, False, True], 1), ([], 0)],
)
def test_consumed_prefix(flags: list[bool], expected: int) -> None:
    assert C.consumed_prefix(flags) == expected


# --- advance -----------------------------------------------------------------------------------------------------


def one(provider: ProviderCursor, outcome: Success | Failure) -> Advance:
    return C.advance(state(commons=provider, nasa=ProviderCursor(off=0, done=True)), {"commons": outcome})


def ok(native: int, size: int, flags: list[bool], *, clips: int | None = None, exhausted: bool = False, nxt: str | None = None) -> Success:
    return Success(
        native_count=native,
        size=size,
        clip_count=len(flags) if clips is None else clips,
        consumed_flags=flags,
        exhausted=exhausted,
        native_next=nxt,
    )


def test_advance_by_emitted_prefix() -> None:
    result = one(ProviderCursor(off=10), ok(5, 5, [True, True, False, True, False], nxt="n2"))
    assert result.state.p["commons"] == ProviderCursor(off=12, done=False, fails=0, native="n2")
    assert result.gave_up == ()
    assert result.empty_progress == ()


def test_fully_hidden_window_advances() -> None:
    assert one(ProviderCursor(off=0), ok(4, 4, [True] * 4)).state.p["commons"].off == 4


def test_dropped_items_advance_by_native_count() -> None:
    result = one(ProviderCursor(off=0), ok(5, 5, [True, False, False], clips=3))
    assert result.state.p["commons"] == ProviderCursor(off=5, done=False)


def test_short_native_page_is_done_even_when_clip_count_is_smaller() -> None:
    result = one(ProviderCursor(off=0), ok(3, 5, [True], clips=1))
    assert result.state.p["commons"] == ProviderCursor(off=3, done=True)


def test_empty_non_exhausted_page_is_done_with_empty_progress() -> None:
    result = one(ProviderCursor(off=7), ok(0, 5, []))
    assert result.state.p["commons"] == ProviderCursor(off=7, done=True)
    assert result.empty_progress == ("commons",)


def test_empty_exhausted_page_is_done_without_warning() -> None:
    result = one(ProviderCursor(off=7), ok(0, 5, [], exhausted=True))
    assert result.state.p["commons"].done
    assert result.empty_progress == ()


def test_exhausted_is_done() -> None:
    result = one(ProviderCursor(off=0), ok(5, 5, [True] * 5, exhausted=True))
    assert result.state.p["commons"] == ProviderCursor(off=5, done=True)


def test_final_window_with_unconsumed_items_is_not_done() -> None:
    result = one(ProviderCursor(off=0), ok(3, 5, [True, False, False], exhausted=True))
    assert result.state.p["commons"] == ProviderCursor(off=1, done=False)


def test_failure_keeps_off_and_increments_fails() -> None:
    result = one(ProviderCursor(off=9, native="t"), Failure())
    assert result.state.p["commons"] == ProviderCursor(off=9, fails=1, native="t")
    assert result.gave_up == ()


def test_success_after_failure_resets_fails() -> None:
    result = one(ProviderCursor(off=9, fails=1), ok(2, 2, [True, True]))
    assert result.state.p["commons"] == ProviderCursor(off=11, fails=0)


def test_two_consecutive_failures_give_up() -> None:
    first = one(ProviderCursor(off=3), Failure())
    second = C.advance(first.state, {"commons": Failure()})
    assert second.state.p["commons"] == ProviderCursor(off=3, done=True, fails=2)
    assert second.gave_up == ("commons",)
    assert C.encode(second.state) is None


def test_providers_without_outcome_are_unchanged() -> None:
    s = state(commons=ProviderCursor(off=1), nasa=ProviderCursor(off=2))
    result = C.advance(s, {"nasa": ok(1, 5, [True])})
    assert result.state.p["commons"] == ProviderCursor(off=1)
    assert result.state.p["nasa"] == ProviderCursor(off=3, done=True)
    assert result.state.qh == s.qh


# --- page_window -------------------------------------------------------------------------------------------------


def test_page_window_from_zero() -> None:
    assert C.page_window(0, 10) == [(1, 10, slice(0, 10))]


def test_page_window_aligned() -> None:
    assert C.page_window(20, 10) == [(3, 10, slice(0, 10))]


def test_page_window_unaligned_spans_two_pages() -> None:
    assert C.page_window(13, 10) == [(2, 10, slice(3, 10)), (3, 10, slice(0, 3))]


def test_page_window_size_one() -> None:
    assert C.page_window(5, 1) == [(6, 1, slice(0, 1))]


def test_decode_size_limit_is_exactly_max_cursor_bytes() -> None:
    assert len(base64.urlsafe_b64encode(b"x" * C.MAX_CURSOR_BYTES).decode().rstrip("=")) == C._MAX_TOKEN_CHARS
    invalid(base64.urlsafe_b64encode(b"x" * (C.MAX_CURSOR_BYTES + 1)).decode().rstrip("="))
