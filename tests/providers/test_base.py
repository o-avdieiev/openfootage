from collections.abc import Awaitable, Callable

import pytest
from pydantic import ValidationError

from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.models import Clip, MediaType, Rendition
from openfootage.providers.base import (
    EXPLICIT_ONLY_IMAGE_CONTAINERS,
    IMAGE_CONTAINERS,
    PROTOCOL_VERSION,
    SUPPORTED_PROTOCOL_VERSIONS,
    WEB_IMAGE_CONTAINERS,
    MetadataFilters,
    ProviderInfo,
    ProviderPage,
    ProviderSearch,
    ServerFilter,
    fetch_page_window,
    pick_rendition,
    supported_media_types,
    validate_clip_id,
    warn_if_unflagged,
)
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


# --- v0.3: protocol 2, media types and image renditions -------------------------------------------------------------


def test_protocol_versions() -> None:
    assert PROTOCOL_VERSION == 2
    assert frozenset({1, 2}) == SUPPORTED_PROTOCOL_VERSIONS


def test_provider_info_media_types_default_and_non_empty() -> None:
    assert FakeProvider.info.media_types == frozenset({MediaType.VIDEO, MediaType.IMAGE})
    data = FakeProvider.info.model_dump()
    del data["media_types"]
    assert ProviderInfo.model_validate(data).media_types == frozenset({MediaType.VIDEO})
    with pytest.raises(ValidationError):
        ProviderInfo.model_validate({**data, "media_types": frozenset()})


def test_protocol_1_provider_is_video_only() -> None:
    v1 = FakeProvider.info.model_copy(update={"protocol_version": 1})
    assert supported_media_types(v1) == frozenset({MediaType.VIDEO})
    assert supported_media_types(FakeProvider.info) == frozenset({MediaType.VIDEO, MediaType.IMAGE})


def test_provider_search_defaults() -> None:
    request = ProviderSearch(query="q", offset=0, size=1, filters=MetadataFilters(), deadline=0.0)
    assert request.media_type is MediaType.VIDEO
    assert request.commercial_only is False
    filters = MetadataFilters(min_width=800, orientation="portrait")
    assert (filters.min_width, filters.orientation) == (800, "portrait")
    assert {ServerFilter.MIN_WIDTH, ServerFilter.ORIENTATION} <= set(ServerFilter)


def _img(rid: str, container: str, width: int | None = None, height: int | None = None, size: int | None = None) -> Rendition:
    return Rendition(id=rid, url=f"https://m.example/{rid}", container=container, width=width, height=height, bytes=size)


IMAGE_RENDITIONS = [
    _img("orig", "tif", 9000, 6000, 150_000_000),
    _img("svg", "svg"),
    _img("large", "jpg", 3000, 2000, 2_000_000),
    _img("web", "webp", 1200, 800, 90_000),
    _img("thumb", "png", 300, 200, 50_000),
]


def test_image_best_and_smallest_prefer_web_renderable() -> None:
    assert pick_rendition(IMAGE_RENDITIONS, "best", media_type=MediaType.IMAGE).id == "large"
    assert pick_rendition(IMAGE_RENDITIONS, "smallest", media_type=MediaType.IMAGE).id == "thumb"
    assert pick_rendition(IMAGE_RENDITIONS, "orig", media_type=MediaType.IMAGE).id == "orig"
    assert pick_rendition(IMAGE_RENDITIONS, "svg", media_type=MediaType.IMAGE).id == "svg"


def test_image_best_falls_back_when_nothing_is_web_renderable() -> None:
    others = [_img("orig", "tiff", 9000, 6000), _img("jp2", "jp2", 4000, 3000)]
    assert pick_rendition(others, "best", media_type=MediaType.IMAGE).id == "jp2"
    assert pick_rendition([_img("orig", "TIF", 10, 10)], "best", media_type=MediaType.IMAGE).id == "orig"
    assert pick_rendition([_img("v", "svg")], "smallest", media_type=MediaType.IMAGE).id == "v"


def test_video_pick_is_unchanged_by_image_containers() -> None:
    renditions = [_r("hd", 1080, 900), _img("preview", "gif", 4000, 3000, 5_000_000)]
    assert pick_rendition(renditions, "best").id == "preview"  # video: largest frame, whatever the container


def test_container_sets() -> None:
    assert frozenset({"jpg", "jpeg", "png", "webp", "gif", "avif"}) == WEB_IMAGE_CONTAINERS
    assert frozenset({"tif", "tiff", "svg"}) == EXPLICIT_ONLY_IMAGE_CONTAINERS
    assert WEB_IMAGE_CONTAINERS | EXPLICIT_ONLY_IMAGE_CONTAINERS <= IMAGE_CONTAINERS


def _flag_page(*reasons: str | None, known: bool = True) -> ProviderPage:
    lic = scripted_license(True) if known else scripted_license(None)
    clips = tuple(
        Clip(source="x", clip_id=f"c{i}", title="T", page_url="https://x.example/1", license=lic, unusable_reason=reason)
        for i, reason in enumerate(reasons)
    )
    return ProviderPage(clips=clips, native_count=len(clips), exhausted=True)


@pytest.mark.parametrize(
    ("page", "warned"),
    [
        (_flag_page("no flag", "no flag"), True),
        (_flag_page("no flag", "other"), True),
        (_flag_page("no flag", None, known=False), True),  # the other item is premium: unknown licence
        (_flag_page("no flag", None), False),  # some items are marked free, so the flag exists
        (_flag_page("other"), False),
        (_flag_page(), False),
    ],
)
def test_warn_if_unflagged(page: ProviderPage, warned: bool) -> None:
    warnings = warn_if_unflagged(page, "x", "no flag").warnings
    assert [w.code for w in warnings] == ([ErrorCode.LICENSE_FLAG_MISSING] if warned else [])
