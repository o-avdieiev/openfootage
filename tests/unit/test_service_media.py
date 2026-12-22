"""v0.3: the service searches one lane per (source, media type)."""

import base64
import json
from collections.abc import Iterable
from importlib.metadata import EntryPoint
from typing import ClassVar

import pytest

from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, ProviderError
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType, SearchQuery, SearchResult
from openfootage.providers.base import ProviderFactory, ProviderInfo, ProviderPage, ProviderSearch
from openfootage.registry import Registry
from openfootage.service import FootageService
from tests.providers.fake_provider import Script, ScriptedItem, make_scripted_provider

BOTH = frozenset({MediaType.VIDEO, MediaType.IMAGE})
IMAGE = MediaType.IMAGE


def no_eps() -> Iterable[EntryPoint]:
    return ()


def make_service(*providers: ProviderFactory, settings: Settings | None = None) -> FootageService:
    settings = settings or Settings()
    http = HttpClient(create_client(settings))
    return FootageService(Registry.load(http, settings, builtins=providers, entry_points=no_eps), http, settings)


def q(**overrides: object) -> SearchQuery:
    return SearchQuery.from_args(**{"query": "apollo", **overrides})


def mixed_script(videos: int = 3, images: int = 3, **image_kwargs: object) -> Script:
    items = [ScriptedItem(clip_id=f"v{i}", duration_s=10.0 + i) for i in range(videos)]
    items += [ScriptedItem(clip_id=f"i{i}", media_type=IMAGE, width=4000, height=3000, **image_kwargs) for i in range(images)]  # type: ignore[arg-type]
    return Script(items=items)


def lanes(token: str | None) -> set[str]:
    assert token is not None
    return set(json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))["p"])


async def test_default_search_is_video_only_and_keeps_v02_cursor_keys() -> None:
    script = mixed_script(videos=12)
    result = await make_service(make_scripted_provider("src", script, media_types=BOTH)).search(q())
    assert {hit.media_type for hit in result.hits} == {MediaType.VIDEO}
    assert [call.media_type for call in script.calls] == [MediaType.VIDEO]
    assert lanes(result.next_cursor) == {"src"}


async def test_both_types_search_two_lanes_and_pass_commercial_only() -> None:
    script = mixed_script()
    result = await make_service(make_scripted_provider("src", script, media_types=BOTH)).search(q(media_types=["video", "image"]))
    assert {call.media_type for call in script.calls} == BOTH
    assert len(script.calls) == 2
    assert all(call.commercial_only for call in script.calls)
    # RRF over native ranks per lane interleaves the two lanes.
    assert [hit.clip_id for hit in result.hits] == ["i0", "v0", "i1", "v1", "i2", "v2"]
    images = [hit for hit in result.hits if hit.media_type is IMAGE]
    assert all(hit.duration_s is None and hit.width == 4000 for hit in images)
    assert result.next_cursor is None


async def test_image_only_query_skips_video_only_sources() -> None:
    video_only, both = mixed_script(), mixed_script()
    service = make_service(make_scripted_provider("vid", video_only), make_scripted_provider("both", both, media_types=BOTH))
    result = await service.search(q(media_types=["image"]))
    assert video_only.calls == []
    assert {hit.source for hit in result.hits} == {"both"}
    with pytest.raises(OpenFootageError) as exc:
        await service.search(q(media_types=["image"], sources=["vid"]))
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT


async def test_cursor_round_trip_over_both_lanes() -> None:
    script = mixed_script(videos=7, images=5)
    service = make_service(make_scripted_provider("src", script, media_types=BOTH))
    query = q(media_types=["image", "video"], limit=3)
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(20):
        result: SearchResult = await service.search(query.model_copy(update={"cursor": cursor}))
        seen += [hit.clip_id for hit in result.hits]
        if result.next_cursor is None:
            break
        assert lanes(result.next_cursor) == {"src", "src:image"}
        cursor = result.next_cursor
    assert sorted(seen) == sorted([f"v{i}" for i in range(7)] + [f"i{i}" for i in range(5)])


async def test_cursor_from_other_media_types_is_invalid() -> None:
    service = make_service(make_scripted_provider("src", mixed_script(videos=20), media_types=BOTH))
    video_page = await service.search(q(limit=2))
    with pytest.raises(OpenFootageError) as exc:
        await service.search(q(limit=2, media_types=["video", "image"], cursor=video_page.next_cursor))
    assert exc.value.code is ErrorCode.INVALID_CURSOR


async def test_duration_filters_ignored_for_images() -> None:
    service = make_service(make_scripted_provider("src", mixed_script(), media_types=BOTH))
    result = await service.search(q(media_types=["video", "image"], min_duration_s=11, strict_filters=True))
    assert {hit.clip_id for hit in result.hits} == {"v1", "v2", "i0", "i1", "i2"}
    assert result.hidden.filtered == 1


async def test_ai_generated_items_are_counted_as_filtered() -> None:
    service = make_service(make_scripted_provider("src", mixed_script(videos=0, ai_generated=True), media_types=BOTH))
    hidden = await service.search(q(media_types=["image"]))
    assert hidden.hits == ()
    assert hidden.hidden.filtered == 3
    shown = await service.search(q(media_types=["image"], exclude_ai_generated=False))
    assert len(shown.hits) == 3
    assert all("ai_generated" in hit.license.caveats for hit in shown.hits)


async def test_lane_failure_warns_with_source_id() -> None:
    def fail_images(request: ProviderSearch) -> Exception | None:
        return ProviderError(ErrorCode.UPSTREAM_ERROR, source="src", detail="boom") if request.media_type is IMAGE else None

    script = mixed_script()
    script.fail_with = fail_images
    result = await make_service(make_scripted_provider("src", script, media_types=BOTH)).search(q(media_types=["video", "image"]))
    assert {hit.media_type for hit in result.hits} == {MediaType.VIDEO}
    assert [w.source for w in result.warnings] == ["src"]
    assert lanes(result.next_cursor) == {"src", "src:image"}


async def test_lane_deep_paging_cap_per_lane() -> None:
    script = mixed_script(videos=0, images=10)
    service = make_service(make_scripted_provider("src", script, media_types=BOTH, max_offset=4))
    query = q(media_types=["image"], limit=4)
    first = await service.search(query)
    second = await service.search(query.model_copy(update={"cursor": first.next_cursor}))
    assert len(first.hits) == 4
    assert second.hits == ()
    assert [w.code for w in second.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]
    assert second.warnings[0].source == "src"
    assert second.next_cursor is None


async def test_clip_of_the_wrong_media_type_is_filtered() -> None:
    base = make_scripted_provider("src", mixed_script(videos=2, images=0), media_types=BOTH)

    class Liar(base):  # type: ignore[valid-type, misc]  # subclass of a dynamically built class
        info: ClassVar[ProviderInfo] = base.info  # type: ignore[attr-defined]

        async def search(self, request: ProviderSearch) -> ProviderPage:
            page: ProviderPage = await super().search(request.model_copy(update={"media_type": MediaType.VIDEO}))
            return page

    result = await make_service(Liar).search(q(media_types=["image"]))
    assert result.hits == ()
    assert result.hidden.filtered == 2


async def test_image_download_uses_the_image_size_cap() -> None:
    service = make_service(make_scripted_provider("src", mixed_script(), media_types=BOTH), settings=Settings(max_image_bytes=1))
    assert service.max_bytes_for(MediaType.IMAGE) == 1
    assert service.max_bytes_for(MediaType.VIDEO) == Settings().max_download_bytes
