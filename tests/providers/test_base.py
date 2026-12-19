from collections.abc import Awaitable, Callable

import pytest

from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.models import Clip, Rendition
from openfootage.providers.base import ProviderPage, fetch_page_window, pick_rendition, validate_clip_id
from tests.providers.fake_provider import FakeProvider, scripted_license


def test_politeness_uses_settings_timeout_unless_overridden() -> None:
    info = FakeProvider.info
    assert info.politeness(Settings(provider_timeout_s=3)).timeout_s == 3
    custom = info.model_copy(update={"timeout_s": 10.0, "max_concurrency": 1, "min_interval_s": 1.0})
    polite = custom.politeness(Settings())
    assert (polite.timeout_s, polite.max_concurrency, polite.min_interval_s) == (10.0, 1, 1.0)


def test_validate_clip_id_normalises_nfc() -> None:
    info = FakeProvider.info.model_copy(update={"clip_id_pattern": r"[^/]{1,50}"})
    assert validate_clip_id(info, "Cafe\u0301 clip") == "Caf\u00e9 clip"


@pytest.mark.parametrize("bad", ["", "UPPER", "a b", "%2E%2E", "a%2Fb", "a%5cb", "ok\x7f"])
def test_validate_clip_id_rejects(bad: str) -> None:
    with pytest.raises(OpenFootageError) as exc:
        validate_clip_id(FakeProvider.info, bad)
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT
    assert "fake" in exc.value.model_message()


def _r(rid: str, height: int | None = None, size: int | None = None, width: int | None = None) -> Rendition:
    return Rendition(id=rid, url=f"https://m.example/{rid}", container="mp4", height=height, width=width, bytes=size)


def test_pick_rendition_by_id_best_and_smallest() -> None:
    renditions = [_r("hd", 1080, 900), _r("sd", 480, 100), _r("unknown"), _r("hd2", 1080, 1000, 1920)]
    assert pick_rendition(renditions, "sd").id == "sd"
    assert pick_rendition(renditions, "best").id == "hd2"
    assert pick_rendition(renditions, "smallest").id == "sd"
    assert pick_rendition([_r("a"), _r("b", 240)], "smallest").id == "a"


@pytest.mark.parametrize(("renditions", "wanted"), [([], "best"), ([], "smallest"), ([_r("a")], "b")])
def test_pick_rendition_not_found(renditions: list[Rendition], wanted: str) -> None:
    with pytest.raises(OpenFootageError) as exc:
        pick_rendition(renditions, wanted, source="fake")
    assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND
    assert wanted in exc.value.model_message()


def _clip(n: int) -> Clip:
    return Clip(source="p", clip_id=f"c{n}", title=f"clip {n}", page_url=f"https://x.example/{n}", license=scripted_license(True))


def _pager(
    total: int, *, dropped: frozenset[int] = frozenset(), warn: bool = False
) -> tuple[list[tuple[int, int]], Callable[[int, int], Awaitable[ProviderPage]]]:
    calls: list[tuple[int, int]] = []

    async def fetch(page: int, page_size: int) -> ProviderPage:
        calls.append((page, page_size))
        start = (page - 1) * page_size
        native = list(range(start, min(start + page_size, total)))
        clips = tuple(_clip(n) for n in native if n not in dropped)
        warnings = (ProviderError(ErrorCode.UPSTREAM_ERROR, source="p", detail="w").to_warning(),) if warn else ()
        return ProviderPage(clips=clips, native_count=len(native), exhausted=False, total=total, warnings=warnings)

    return calls, fetch


async def test_fetch_page_window_aligned() -> None:
    calls, fetch = _pager(100)
    page = await fetch_page_window(20, 10, fetch)
    assert calls == [(3, 10)]
    assert [c.clip_id for c in page.clips] == [f"c{n}" for n in range(20, 30)]
    assert (page.native_count, page.exhausted, page.total) == (10, False, 100)


async def test_fetch_page_window_unaligned_uses_two_pages() -> None:
    calls, fetch = _pager(100, warn=True)
    page = await fetch_page_window(13, 10, fetch)
    assert calls == [(2, 10), (3, 10)]
    assert [c.clip_id for c in page.clips] == [f"c{n}" for n in range(13, 23)]
    assert page.native_count == 10
    assert len(page.warnings) == 2


async def test_fetch_page_window_short_first_page_is_exhausted() -> None:
    calls, fetch = _pager(15)
    page = await fetch_page_window(13, 10, fetch)
    assert calls == [(2, 10)]
    assert [c.clip_id for c in page.clips] == ["c13", "c14"]
    assert page.native_count == 2
    assert page.exhausted


async def test_fetch_page_window_short_second_page_is_exhausted() -> None:
    _calls, fetch = _pager(25)
    page = await fetch_page_window(13, 10, fetch)
    assert page.native_count == 10
    assert page.exhausted


async def test_fetch_page_window_counts_native_span_when_items_dropped() -> None:
    _calls, fetch = _pager(100, dropped=frozenset({21}))
    page = await fetch_page_window(20, 10, fetch)
    assert page.native_count == 10
    assert len(page.clips) == 9
