"""v0.3 media types in the models, filters, dedupe and the cursor."""

import pytest
from pydantic import ValidationError

from openfootage import cursor as C
from openfootage import ranking as R
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.licenses import AttributionParts, build_license
from openfootage.models import (
    SCHEMA_VERSION,
    SIDECAR_SCHEMA,
    Caveat,
    Clip,
    Confidence,
    FilterName,
    MediaType,
    Origin,
    RightsBasis,
    SearchQuery,
    SourceInfo,
)
from openfootage.ranking import Verdict
from tests.providers.fake_provider import scripted_license

# A cursor encoded by openfootage v0.2 for q(query="Apollo launch", min_height=720) over sources ("aa", "bb").
V02_CURSOR = (
    "eyJ2IjoxLCJxaCI6ImIyMjRlY2Y4NjQ5MGJmOTQiLCJwIjp7ImFhIjp7Im9mZiI6MywiZG9uZSI6ZmFsc2UsImZhaWxzIjowLCJuYXRpdmUiOm51bGx9LCJiYiI6"
    "eyJvZmYiOjUsImRvbmUiOnRydWUsImZhaWxzIjowLCJuYXRpdmUiOm51bGx9fX0"
)
V02_QH = "b224ecf86490bf94"


def q(**overrides: object) -> SearchQuery:
    return SearchQuery.from_args(**{"query": "apollo launch", **overrides})


def clip(
    clip_id: str = "c1",
    *,
    media_type: MediaType = MediaType.IMAGE,
    title: str = "Apollo launch",
    width: int | None = None,
    height: int | None = None,
    duration: float | None = None,
    caveats: tuple[Caveat, ...] = (),
    confidence: Confidence = Confidence.EXPLICIT_PER_ITEM,
    source: str = "nasa",
) -> Clip:
    lic = scripted_license(True, confidence=confidence)
    if caveats:
        parts = AttributionParts(title=title, author=None, source_name="S", page_url="https://x.example/")
        lic = build_license(license_id="CC-BY-4.0", basis=RightsBasis.CC_LICENSE, confidence=confidence, parts=parts, caveats=caveats)
    return Clip(
        source=source,
        clip_id=clip_id,
        media_type=media_type,
        title=title,
        width=width,
        height=height,
        duration_s=duration,
        page_url=f"https://x.example/{clip_id}",
        license=lic,
    )


# --- models -------------------------------------------------------------------------------------------------------


def test_media_type_values_and_schema_versions() -> None:
    assert [m.value for m in MediaType] == ["video", "image"]
    assert SCHEMA_VERSION == "2"
    assert SIDECAR_SCHEMA == "openfootage.sidecar/2"


def test_clip_defaults_to_video() -> None:
    c = Clip(source="s", clip_id="a", title="t", page_url="https://x.example/", license=scripted_license(True))
    assert c.media_type is MediaType.VIDEO


def test_query_defaults_keep_v02_meaning() -> None:
    query = q()
    assert query.media_types == (MediaType.VIDEO,)
    assert query.min_width is None
    assert query.orientation is None
    assert query.exclude_ai_generated is True


@pytest.mark.parametrize("value", [["image"], ["video", "image"], ["image", "video"]])
def test_query_accepts_media_types(value: list[str]) -> None:
    assert q(media_types=value).media_types == tuple(MediaType(v) for v in value)


@pytest.mark.parametrize("value", [[], ["image", "image"], ["video", "image", "video"], ["audio"], "image"])
def test_query_rejects_bad_media_types(value: object) -> None:
    with pytest.raises(ValidationError):
        q(media_types=value)


@pytest.mark.parametrize(("field", "value"), [("min_width", 0), ("min_width", 15361), ("orientation", "diagonal"), ("min_width", "10")])
def test_query_rejects_bad_image_filters(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        q(**{field: value})


def test_filter_names_include_image_filters() -> None:
    assert FilterName.MIN_WIDTH.value == "min_width"
    assert FilterName.ORIENTATION.value == "orientation"


def test_source_info_carries_media_types() -> None:
    info = SourceInfo(
        id="x",
        name="X",
        enabled=True,
        disabled_reason=None,
        origin=Origin.BUILTIN,
        license_summary="",
        homepage="https://x.example",
        terms_url="https://x.example",
        media_types=(MediaType.VIDEO, MediaType.IMAGE),
    )
    assert info.model_dump(mode="json")["media_types"] == ["video", "image"]


# --- filters ------------------------------------------------------------------------------------------------------


def test_duration_filters_never_apply_to_images() -> None:
    query = q(min_duration_s=5, max_duration_s=60, strict_filters=True)
    candidate = R.classify(clip(), 0, query)
    assert (candidate.verdict, candidate.unverified) == (Verdict.VISIBLE, ())


def test_duration_filters_still_apply_to_video() -> None:
    query = q(min_duration_s=5)
    assert R.classify(clip(media_type=MediaType.VIDEO, duration=2), 0, query).verdict is Verdict.FILTERED
    assert R.classify(clip(media_type=MediaType.VIDEO), 0, query).unverified == (FilterName.MIN_DURATION,)


@pytest.mark.parametrize("media_type", list(MediaType))
def test_min_width_filters_every_media_type(media_type: MediaType) -> None:
    query = q(min_width=1920)
    assert R.classify(clip(media_type=media_type, width=1280), 0, query).verdict is Verdict.FILTERED
    assert R.classify(clip(media_type=media_type, width=1920), 0, query).verdict is Verdict.VISIBLE
    unknown = R.classify(clip(media_type=media_type), 0, query)
    assert (unknown.verdict, unknown.unverified) == (Verdict.VISIBLE, (FilterName.MIN_WIDTH,))
    assert R.classify(clip(media_type=media_type), 0, q(min_width=1920, strict_filters=True)).verdict is Verdict.UNVERIFIED


@pytest.mark.parametrize(
    ("width", "height", "orientation", "visible"),
    [
        (1920, 1080, "landscape", True),
        (1920, 1080, "portrait", False),
        (1080, 1920, "portrait", True),
        (1000, 1000, "square", True),
        (1100, 1000, "square", True),
        (900, 1000, "square", True),
        (1111, 1000, "square", False),
        (1111, 1000, "landscape", True),
        (1000, 1100, "landscape", False),
        (899, 1000, "portrait", True),
    ],
)
def test_orientation_filter(width: int, height: int, orientation: str, visible: bool) -> None:
    verdict = R.classify(clip(width=width, height=height), 0, q(orientation=orientation)).verdict
    assert verdict is (Verdict.VISIBLE if visible else Verdict.FILTERED)


def test_orientation_unknown_is_unverified() -> None:
    candidate = R.classify(clip(width=1920), 0, q(orientation="landscape"))
    assert (candidate.verdict, candidate.unverified) == (Verdict.VISIBLE, (FilterName.ORIENTATION,))


def test_ai_generated_is_hidden_by_default_and_reachable() -> None:
    ai = clip(caveats=(Caveat.AI_GENERATED,))
    assert R.classify(ai, 0, q()).verdict is Verdict.FILTERED
    assert R.classify(ai, 0, q(exclude_ai_generated=False)).verdict is Verdict.VISIBLE
    assert R.classify(clip(), 0, q()).verdict is Verdict.VISIBLE


# --- dedupe -------------------------------------------------------------------------------------------------------


def visible(*clips: Clip) -> list[R.Candidate]:
    return [R.Candidate(c, i, Verdict.VISIBLE, ()) for i, c in enumerate(clips)]


def test_dedupe_never_merges_across_media_types() -> None:
    video = clip("v", media_type=MediaType.VIDEO, width=1920, height=1080, duration=10)
    image = clip("i", width=1920, height=1080)
    kept, duplicates = R.dedupe(visible(video, image))
    assert len(kept) == 2
    assert duplicates == []


def image(clip_id: str, source: str, page_url: str, **size: int) -> Clip:
    return clip(clip_id, source=source, width=size.get("width"), height=size.get("height")).model_copy(update={"page_url": page_url})


def test_dedupe_never_merges_images_on_title_and_aspect_ratio() -> None:
    photos = [
        clip("a", source="unsplash", title="Kyiv", width=3000, height=2000),
        clip("b", source="pexels", title="Kyiv", width=6000, height=4000),
        clip("c", source="unsplash", title="Kyiv", width=3000, height=2000),
    ]
    kept, duplicates = R.dedupe(visible(*photos))
    assert (len(kept), duplicates) == (3, [])


@pytest.mark.parametrize(
    ("url", "other"),
    [
        ("https://commons.wikimedia.org/wiki/File:Starry_Night.jpg", "http://commons.wikimedia.org/wiki/File:Starry%20Night.jpg"),
        ("https://www.clevelandart.org/art/1958.31", "https://clevelandart.org/art/1958.31/#image"),
        ("https://museum.example/work?id=7", "https://MUSEUM.example/work?id=7"),
    ],
)
def test_dedupe_images_on_the_same_landing_page(url: str, other: str) -> None:
    kept, duplicates = R.dedupe(
        visible(image("a", "museum", url, width=2000, height=1584), image("b", "index", other, width=1000, height=792))
    )
    assert [c.clip.clip_id for c in kept] == ["a"]
    assert [c.clip.clip_id for c in duplicates] == ["b"]


@pytest.mark.parametrize(
    "clips",
    [
        # another crop
        [("a", "museum", "https://m.example/1", 2000, 1584), ("b", "index", "https://m.example/1", 1000, 1000)],
        # another query string is another item
        [("a", "museum", "https://m.example/w?id=1", 100, 100), ("b", "index", "https://m.example/w?id=2", 100, 100)],
        # one source, two ids: two photos of one object
        [("a", "museum", "https://m.example/1", 100, 100), ("b", "museum", "https://m.example/1", 100, 100)],
        # a page that lists several photos in one source identifies none of them
        [
            ("a", "museum", "https://m.example/1", 100, 100),
            ("b", "index", "https://m.example/1", 100, 100),
            ("c", "index", "https://m.example/1", 100, 100),
        ],
        # a site root or a malformed URL identifies nothing
        [("a", "museum", "https://m.example/", 100, 100), ("b", "index", "https://m.example/", 100, 100)],
        [("a", "museum", "https://[m.example/1", 100, 100), ("b", "index", "https://[m.example/1", 100, 100)],
    ],
)
def test_dedupe_keeps_images_without_a_shared_identity(clips: list[tuple[str, str, str, int, int]]) -> None:
    photos = [image(clip_id, source, url, width=width, height=height) for clip_id, source, url, width, height in clips]
    kept, duplicates = R.dedupe(visible(*photos))
    assert (len(kept), duplicates) == (len(clips), [])


def test_dedupe_parses_each_landing_page_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    original = R.page_identity

    def counted(clip: Clip) -> str | None:
        calls.append(clip.clip_id)
        return original(clip)

    monkeypatch.setattr(R, "page_identity", counted)
    photos = [image(f"c{i}", f"s{i % 5}", f"https://m.example/{i}", width=100, height=100) for i in range(50)]
    R.dedupe(visible(*photos))
    assert len(calls) == 50


def test_dedupe_same_source_id() -> None:
    kept, duplicates = R.dedupe(visible(clip("a"), clip("a")))
    assert (len(kept), len(duplicates)) == (1, 1)


def test_video_dedupe_unchanged() -> None:
    a = clip("a", media_type=MediaType.VIDEO, duration=10.0)
    b = clip("b", media_type=MediaType.VIDEO, duration=10.8)
    _kept, duplicates = R.dedupe(visible(a, b))
    assert [c.clip.clip_id for c in duplicates] == ["b"]


def test_to_hit_carries_media_type_and_width() -> None:
    hit = R.to_hit(R.Candidate(clip(width=4000, height=3000), 0, Verdict.VISIBLE, ()))
    assert hit.media_type is MediaType.IMAGE
    assert (hit.width, hit.height, hit.duration_s) == (4000, 3000, None)


# --- cursor -------------------------------------------------------------------------------------------------------


def test_lane_keys() -> None:
    assert C.lane_key("nasa", MediaType.VIDEO) == "nasa"
    assert C.lane_key("nasa", MediaType.IMAGE) == "nasa:image"
    assert C.lane_source("nasa:image") == "nasa"
    assert C.lane_source("nasa") == "nasa"


def test_v02_cursor_still_decodes() -> None:
    query = SearchQuery.from_args(query="Apollo launch", min_height=720)
    assert C.query_hash(query, ["aa", "bb"]) == V02_QH
    state = C.decode(V02_CURSOR, expected_qh=V02_QH, sources=["aa", "bb"], max_offsets={"aa": None, "bb": None})
    assert state.p["aa"].off == 3
    assert state.p["bb"].done is True


def test_qh_ignores_image_fields_only_at_their_defaults() -> None:
    base = C.query_hash(q(), ["a"])
    assert base == C.query_hash(q(media_types=["video"], exclude_ai_generated=True), ["a"])
    for change in (
        {"media_types": ["image"]},
        {"media_types": ["video", "image"]},
        {"min_width": 800},
        {"orientation": "portrait"},
        {"exclude_ai_generated": False},
    ):
        assert C.query_hash(q(**change), ["a"]) != base, change


def test_cursor_from_other_media_types_is_invalid() -> None:
    video = q()
    both = q(media_types=["video", "image"])
    lanes = ["a", "a:image"]
    token = C.encode(C.initial_state(both, ["a"], lanes=lanes))
    assert token is not None
    assert C.decode(token, expected_qh=C.query_hash(both, ["a"]), sources=lanes, max_offsets={}).p.keys() == set(lanes)
    with pytest.raises(OpenFootageError) as exc:
        C.decode(token, expected_qh=C.query_hash(video, ["a"]), sources=["a"], max_offsets={})
    assert exc.value.code is ErrorCode.INVALID_CURSOR
