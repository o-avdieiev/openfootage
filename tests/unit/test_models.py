from collections.abc import Iterator
from typing import cast

import pydantic
import pytest
from pydantic import ValidationError

from openfootage import models
from openfootage.errors import SourceWarning
from openfootage.models import (
    Caveat,
    Confidence,
    HiddenCounts,
    License,
    LicenseSummary,
    MediaType,
    Origin,
    RightsBasis,
    SearchHit,
    SearchQuery,
)


def make_license(**overrides: object) -> License:
    data: dict[str, object] = {
        "id": "CC-BY-4.0",
        "url": "https://creativecommons.org/licenses/by/4.0/",
        "version": "4.0",
        "basis": RightsBasis.CC_LICENSE,
        "confidence": Confidence.EXPLICIT_PER_ITEM,
        "commercial_use": True,
        "derivatives_allowed": True,
        "attribution_required": True,
        "share_alike": False,
        "attribution_text": '"A" by B is licensed under CC BY 4.0',
    }
    data.update(overrides)
    return License.model_validate(data)


def test_confidence_order_is_declaration_order() -> None:
    members = list(Confidence)
    assert [m.rank() for m in members] == [5, 4, 3, 2, 1, 0]
    assert members[0] is Confidence.EXPLICIT_PER_ITEM
    assert members[-1] is Confidence.UNKNOWN


def test_confidence_at_least() -> None:
    assert Confidence.EXPLICIT_PER_ITEM.at_least(Confidence.INFERRED)
    assert Confidence.INFERRED.at_least(Confidence.INFERRED)
    assert not Confidence.UNKNOWN.at_least(Confidence.INFERRED)
    assert not Confidence.UPLOADER_ASSERTED.at_least(Confidence.SOURCE_DEFAULT)


def test_license_rejects_extra_fields() -> None:
    with pytest.raises(ValidationError):
        make_license(licence="typo")


def test_license_tri_state_accepts_none() -> None:
    lic = make_license(commercial_use=None, derivatives_allowed=None, attribution_required=None, share_alike=None)
    assert lic.commercial_use is None
    assert lic.caveats == frozenset()
    assert lic.alternatives == ()


def test_license_is_frozen_and_strict() -> None:
    lic = make_license(caveats=frozenset({Caveat.MUSIC_RIGHTS}))
    with pytest.raises(ValidationError):
        lic.id = "x"  # type: ignore[misc]  # frozen model: assignment must fail
    with pytest.raises(ValidationError):
        make_license(commercial_use="yes")


def test_license_source_statement_max_300() -> None:
    make_license(source_statement="x" * 300)
    with pytest.raises(ValidationError):
        make_license(source_statement="x" * 301)


def _hit(title: str) -> SearchHit:
    return SearchHit(
        source="nasa",
        clip_id="a",
        media_type=MediaType.VIDEO,
        title=title,
        duration_s=None,
        width=None,
        height=None,
        license=LicenseSummary(id="CC0-1.0", commercial_use=True, confidence=Confidence.EXPLICIT_PER_ITEM),
        page_url="https://example.org/a",
        thumbnail_url=None,
        origin=Origin.BUILTIN,
    )


def test_search_hit_title_max_120() -> None:
    assert _hit("x" * 120).title == "x" * 120
    with pytest.raises(ValidationError):
        _hit("x" * 121)


@pytest.mark.parametrize(
    "args",
    [
        {"query": "apollo", "limit": 0},
        {"query": "apollo", "limit": 51},
        {"query": ""},
        {"query": "x" * 201},
        {"query": "apollo", "min_height": 0},
        {"query": "apollo", "max_duration_s": 0},
        {"query": "apollo", "min_duration_s": -1},
        {"query": "apollo", "cursor": "x" * 4097},
        {"query": "apollo", "unexpected": True},
    ],
)
def test_search_query_bounds(args: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        SearchQuery.from_args(**args)


def test_search_query_defaults() -> None:
    q = SearchQuery.from_args(query="apollo")
    assert q.limit == 10
    assert q.commercial_only is True
    assert q.include_unknown is False
    assert q.min_confidence is Confidence.INFERRED
    assert q.sources is None


def test_search_query_from_args_accepts_list_sources() -> None:
    q = SearchQuery.from_args(query="apollo", sources=["nasa", "commons"], min_confidence="explicit-per-item", min_duration_s=3)
    assert q.sources == ("nasa", "commons")
    assert q.min_confidence is Confidence.EXPLICIT_PER_ITEM
    assert q.min_duration_s == 3.0


def test_search_query_from_args_rejects_string_limit() -> None:
    with pytest.raises(ValidationError):
        SearchQuery.from_args(query="apollo", limit="10")
    with pytest.raises(ValidationError):
        SearchQuery.from_args(query="apollo", commercial_only="true")


def test_hidden_counts_add() -> None:
    a = HiddenCounts(non_commercial=1, unknown_license=2, low_confidence=3, filtered=4, unverified=5, duplicates=6)
    b = HiddenCounts(non_commercial=10, duplicates=1)
    assert a + b == HiddenCounts(non_commercial=11, unknown_license=2, low_confidence=3, filtered=4, unverified=5, duplicates=7)


def _public_models() -> Iterator[type[pydantic.BaseModel]]:
    for value in vars(models).values():
        if isinstance(value, type) and issubclass(value, pydantic.BaseModel) and value.__module__ == models.__name__:
            yield value
    yield SourceWarning


def _walk(node: object) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in cast(dict[str, object], node).items():
            yield key
            yield from _walk(value)
    elif isinstance(node, list):
        for item in cast(list[object], node):
            yield from _walk(item)
    elif isinstance(node, str):
        yield node


def test_public_field_names_use_license_spelling() -> None:
    seen = 0
    for model in _public_models():
        if model in (models.StrictModel, models.InputModel):
            continue
        seen += 1
        for token in _walk(model.model_json_schema()):
            assert "licence" not in token.lower(), (model.__name__, token)
    assert seen >= 10
