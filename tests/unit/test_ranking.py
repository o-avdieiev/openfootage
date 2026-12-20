import pytest
from hypothesis import given
from hypothesis import strategies as st

from openfootage import ranking as R
from openfootage.models import Caveat, Clip, Confidence, FilterName, MediaType, Origin, SearchQuery
from openfootage.ranking import Candidate, Verdict
from tests.providers.fake_provider import scripted_license


def q(**overrides: object) -> SearchQuery:
    return SearchQuery.from_args(**{"query": "apollo launch", **overrides})


def clip(
    clip_id: str = "c1",
    *,
    source: str = "nasa",
    title: str = "Apollo launch",
    commercial: bool | None = True,
    confidence: Confidence = Confidence.EXPLICIT_PER_ITEM,
    duration: float | None = None,
    height: int | None = None,
    description: str | None = None,
    unusable: str | None = None,
) -> Clip:
    return Clip(
        source=source,
        clip_id=clip_id,
        title=title,
        description=description,
        duration_s=duration,
        height=height,
        unusable_reason=unusable,
        page_url=f"https://x.example/{source}/{clip_id}",
        license=scripted_license(commercial, confidence=confidence),
    )


# --- license verdicts (design table, cell by cell) -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("commercial", "commercial_only", "include_unknown", "expected"),
    [
        (True, True, False, Verdict.VISIBLE),
        (True, False, False, Verdict.VISIBLE),
        (False, True, False, Verdict.NON_COMMERCIAL),
        (False, True, True, Verdict.NON_COMMERCIAL),
        (False, False, False, Verdict.VISIBLE),
        (None, True, False, Verdict.UNKNOWN_LICENSE),
        (None, True, True, Verdict.VISIBLE),
        (None, False, False, Verdict.VISIBLE),
    ],
)
def test_license_filtering_table(commercial: bool | None, commercial_only: bool, include_unknown: bool, expected: Verdict) -> None:
    query = q(commercial_only=commercial_only, include_unknown=include_unknown)
    assert R.license_verdict(clip(commercial=commercial).license, query) is expected


def test_min_confidence_raised_hides_lower_confidence() -> None:
    query = q(min_confidence="explicit-per-item")
    assert R.license_verdict(clip(confidence=Confidence.EXPLICIT_PER_ITEM).license, query) is Verdict.VISIBLE
    assert R.license_verdict(clip(confidence=Confidence.UPLOADER_ASSERTED).license, query) is Verdict.LOW_CONFIDENCE


def test_default_min_confidence_accepts_inferred() -> None:
    assert R.license_verdict(clip(confidence=Confidence.INFERRED).license, q()) is Verdict.VISIBLE


def test_min_confidence_ignored_without_commercial_only() -> None:
    query = q(commercial_only=False, min_confidence="explicit-per-item")
    assert R.license_verdict(clip(confidence=Confidence.INFERRED).license, query) is Verdict.VISIBLE


def test_unusable_reason_is_filtered_first() -> None:
    candidate = R.classify(clip(unusable="not a video", commercial=False), 0, q())
    assert candidate.verdict is Verdict.FILTERED


def test_classify_license_before_metadata() -> None:
    assert R.classify(clip(commercial=False, height=100), 0, q(min_height=720)).verdict is Verdict.NON_COMMERCIAL
    assert R.classify(clip(height=100), 3, q(min_height=720)) == Candidate(clip(height=100), 3, Verdict.FILTERED, ())


# --- metadata filters --------------------------------------------------------------------------------------------


def test_metadata_known_values_pass_and_fail() -> None:
    query = q(min_height=720, min_duration_s=5, max_duration_s=60)
    assert R.metadata_verdict(clip(height=1080, duration=30), query) == (Verdict.VISIBLE, ())
    assert R.metadata_verdict(clip(height=480, duration=30), query) == (Verdict.FILTERED, ())
    assert R.metadata_verdict(clip(height=1080, duration=2), query) == (Verdict.FILTERED, ())
    assert R.metadata_verdict(clip(height=1080, duration=61), query) == (Verdict.FILTERED, ())
    assert R.metadata_verdict(clip(height=None, duration=61), query) == (Verdict.FILTERED, ())


def test_metadata_unknown_values_are_unverified() -> None:
    query = q(min_height=720, min_duration_s=5, max_duration_s=60)
    expected = (FilterName.MIN_HEIGHT, FilterName.MIN_DURATION, FilterName.MAX_DURATION)
    assert R.metadata_verdict(clip(), query) == (Verdict.VISIBLE, expected)
    assert R.metadata_verdict(clip(), q()) == (Verdict.VISIBLE, ())


def test_strict_filters_hide_unknown() -> None:
    query = q(min_height=720, strict_filters=True)
    assert R.metadata_verdict(clip(), query) == (Verdict.UNVERIFIED, (FilterName.MIN_HEIGHT,))
    assert R.metadata_verdict(clip(height=720), query) == (Verdict.VISIBLE, ())


# --- dedupe ------------------------------------------------------------------------------------------------------


def cand(c: Clip, rank: int = 0, verdict: Verdict = Verdict.VISIBLE) -> Candidate:
    return Candidate(clip=c, provider_rank=rank, verdict=verdict, unverified=())


def test_dedupe_key() -> None:
    assert R.dedupe_key(clip(title="  Apollo  LAUNCH!! ", duration=12.4)) == (MediaType.VIDEO, "apollo launch", 12)
    assert R.dedupe_key(clip(duration=None)) is None


def test_dedupe_merges_same_title_within_one_second_keeping_higher_confidence() -> None:
    low = cand(clip("a", source="internet_archive", duration=30.0, confidence=Confidence.UPLOADER_ASSERTED), 0)
    high = cand(clip("b", source="commons", duration=30.9, confidence=Confidence.EXPLICIT_PER_ITEM), 5)
    kept, dupes = R.dedupe([low, high])
    assert kept == [high]
    assert dupes == [low]


def test_dedupe_keeps_items_further_apart_than_one_second() -> None:
    kept, dupes = R.dedupe([cand(clip("a", duration=30.0)), cand(clip("b", source="commons", duration=31.5))])
    assert len(kept) == 2
    assert dupes == []


def test_dedupe_equal_confidence_keeps_lower_provider_rank() -> None:
    a = cand(clip("a", source="nasa", duration=10), 4)
    b = cand(clip("b", source="commons", duration=10), 1)
    assert R.dedupe([a, b]) == ([b], [a])


def test_dedupe_full_tie_uses_source_and_clip_id() -> None:
    a = cand(clip("z", source="nasa", duration=10), 1)
    b = cand(clip("a", source="commons", duration=10), 1)
    assert R.dedupe([a, b]) == ([b], [a])


def test_hidden_duplicate_never_removes_visible_item() -> None:
    visible_pd = cand(clip("pd", source="internet_archive", duration=10, confidence=Confidence.INFERRED), 3)
    hidden_nc = cand(clip("nc", source="commons", duration=10, commercial=False), 0, Verdict.NON_COMMERCIAL)
    kept, dupes = R.dedupe([hidden_nc, visible_pd])
    assert kept == [hidden_nc, visible_pd]
    assert dupes == []


def test_unknown_duration_never_merged() -> None:
    kept, dupes = R.dedupe([cand(clip("a")), cand(clip("b", source="commons"))])
    assert len(kept) == 2
    assert dupes == []


# --- ranking -----------------------------------------------------------------------------------------------------


def test_bm25_scores() -> None:
    scores = R.bm25_scores("apollo launch", ["apollo 11 launch", "moon rover", "apollo apollo", ""])
    assert scores[0] > scores[2] > scores[1] == 0.0
    assert scores[3] == 0.0
    assert R.bm25_scores("", ["a"]) == [0.0]
    assert R.bm25_scores("x", []) == []


def test_single_provider_keeps_native_order() -> None:
    cands = [cand(clip(f"c{i}", title="moon" if i % 2 else "apollo launch"), i) for i in range(5)]
    assert [c.provider_rank for c in R.rank(cands, "apollo launch")] == [0, 1, 2, 3, 4]


def test_two_providers_interleave_by_rank() -> None:
    nasa = [cand(clip(f"n{i}", source="nasa"), i) for i in range(3)]
    commons = [cand(clip(f"c{i}", source="commons"), i) for i in range(3)]
    ranked = R.rank([*nasa, *commons], "apollo")
    assert [(c.clip.source, c.provider_rank) for c in ranked] == [
        ("commons", 0),
        ("nasa", 0),
        ("commons", 1),
        ("nasa", 1),
        ("commons", 2),
        ("nasa", 2),
    ]


def test_bm25_breaks_rrf_ties() -> None:
    a = cand(clip("a", source="nasa", title="moon rover"), 0)
    b = cand(clip("b", source="commons", title="apollo launch pad"), 0)
    assert [c.clip.clip_id for c in R.rank([a, b], "apollo launch")] == ["b", "a"]


def test_description_counts_for_bm25() -> None:
    a = cand(clip("a", source="nasa", title="clip", description="apollo launch"), 0)
    b = cand(clip("b", source="commons", title="clip"), 0)
    assert [c.clip.clip_id for c in R.rank([b, a], "apollo")] == ["a", "b"]


def test_rank_is_deterministic_with_identical_scores() -> None:
    a = cand(clip("b", source="nasa", title="same"), 0)
    b = cand(clip("a", source="nasa_two", title="same"), 0)
    c = cand(clip("a", source="nasa", title="same"), 0)
    first = R.rank([a, b, c], "q")
    assert first == R.rank([c, b, a], "q")
    assert [(x.clip.source, x.clip.clip_id) for x in first] == [("nasa", "a"), ("nasa", "b"), ("nasa_two", "a")]


def test_query_text_never_mutates_clip_data() -> None:
    original = clip("a", title="Moon")
    ranked = R.rank([cand(original)], "apollo launch")
    assert ranked[0].clip == original
    assert ranked[0].clip.description is None


@given(st.lists(st.tuples(st.sampled_from(["nasa", "commons", "internet_archive"]), st.integers(0, 500)), min_size=1, max_size=40))
def test_within_provider_order_always_preserved(entries: list[tuple[str, int]]) -> None:
    unique = sorted(set(entries))
    cands = [cand(clip(f"{source}-{rank}", source=source, title=f"t{rank % 7}"), rank) for source, rank in unique]
    ranked = R.rank(cands, "t3 t4")
    for source in {s for s, _ in unique}:
        ranks = [c.provider_rank for c in ranked if c.clip.source == source]
        assert ranks == sorted(ranks)


# --- to_hit ------------------------------------------------------------------------------------------------------


def test_to_hit_truncates_title_and_copies_fields() -> None:
    long = clip("a", title="x" * 300, duration=12.0, height=720)
    hit = R.to_hit(Candidate(long, 0, Verdict.VISIBLE, (FilterName.MIN_DURATION,)))
    assert len(hit.title) == 120
    assert hit.title.endswith("…")
    assert (hit.duration_s, hit.height, hit.origin) == (12.0, 720, Origin.BUILTIN)
    assert hit.license.id == long.license.id
    assert hit.license.confidence == long.license.confidence
    assert "attribution_text" not in hit.license.model_dump()
    assert hit.unverified_filters == (FilterName.MIN_DURATION,)
    assert R.to_hit(cand(clip("b", title="short"))).title == "short"


def test_hit_license_summary_lists_caveats_sorted() -> None:
    base = clip("x")
    lic = base.license.model_copy(update={"caveats": frozenset({Caveat.MUSIC_RIGHTS, Caveat.CONTRACTOR_MADE})})
    hit = R.to_hit(Candidate(base.model_copy(update={"license": lic}), 0, Verdict.VISIBLE, ()))
    assert hit.license.caveats == (Caveat.CONTRACTOR_MADE, Caveat.MUSIC_RIGHTS)
