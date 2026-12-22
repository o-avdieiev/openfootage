"""Filters, dedupe and rank fusion. Pure functions; nothing here knows which provider a clip came from."""

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from urllib.parse import unquote

from openfootage.http import split_url
from openfootage.models import Caveat, Clip, FilterName, License, LicenseSummary, MediaType, Orientation, SearchHit, SearchQuery

RRF_K: Final = 60
TITLE_MAX: Final = 120
DUPLICATE_TOLERANCE_S: Final = 1.0
# Relative; covers the rounding of a scaled-down frame.
ASPECT_TOLERANCE: Final = 0.01
# Aspect ratios (width / height) inside this closed range count as square; above it landscape, below it portrait.
SQUARE_RANGE: Final = (0.9, 1.1)
_BM25_K1: Final = 1.5
_BM25_B: Final = 0.75
_TOKEN_RE: Final = re.compile(r"\w+")


class Verdict(StrEnum):
    VISIBLE = "visible"
    NON_COMMERCIAL = "non_commercial"
    UNKNOWN_LICENSE = "unknown_license"
    LOW_CONFIDENCE = "low_confidence"
    FILTERED = "filtered"
    UNVERIFIED = "unverified"


@dataclass(frozen=True)
class Candidate:
    clip: Clip
    provider_rank: int  # 0-based position in the provider's native order (cursor offset + index)
    verdict: Verdict
    unverified: tuple[FilterName, ...]


def license_verdict(license: License, q: SearchQuery) -> Verdict:
    """Apply ``commercial_only``; ``min_confidence`` qualifies the commercial-use claim, so it only applies with it."""
    if not q.commercial_only:
        return Verdict.VISIBLE
    if license.commercial_use is False:
        return Verdict.NON_COMMERCIAL
    if license.commercial_use is None:
        return Verdict.VISIBLE if q.include_unknown else Verdict.UNKNOWN_LICENSE
    return Verdict.VISIBLE if license.confidence.at_least(q.min_confidence) else Verdict.LOW_CONFIDENCE


def orientation_of(width: int | None, height: int | None) -> Orientation | None:
    """Orientation from the frame size; ``None`` when either side is unknown."""
    if not width or not height:
        return None
    ratio = width / height
    low, high = SQUARE_RANGE
    if ratio > high:
        return "landscape"
    if ratio < low:
        return "portrait"
    return "square"


def metadata_verdict(clip: Clip, q: SearchQuery) -> tuple[Verdict, tuple[FilterName, ...]]:
    """A known value that fails hides the clip; an unknown value passes but is reported, unless ``strict_filters``.

    Size and orientation filters apply to every media type; duration filters to video only (an image never fails
    them and is never unverified on them).
    """
    checks: list[tuple[FilterName, object, bool]] = []
    if q.min_height is not None:
        checks.append((FilterName.MIN_HEIGHT, clip.height, clip.height is not None and clip.height < q.min_height))
    if q.min_width is not None:
        checks.append((FilterName.MIN_WIDTH, clip.width, clip.width is not None and clip.width < q.min_width))
    if q.orientation is not None:
        orientation = orientation_of(clip.width, clip.height)
        checks.append((FilterName.ORIENTATION, orientation, orientation is not None and orientation != q.orientation))
    if clip.media_type is MediaType.VIDEO:
        if q.min_duration_s is not None:
            failed = clip.duration_s is not None and clip.duration_s < q.min_duration_s
            checks.append((FilterName.MIN_DURATION, clip.duration_s, failed))
        if q.max_duration_s is not None:
            failed = clip.duration_s is not None and clip.duration_s > q.max_duration_s
            checks.append((FilterName.MAX_DURATION, clip.duration_s, failed))
    if any(failed for _name, _value, failed in checks):
        return Verdict.FILTERED, ()
    unverified = tuple(name for name, value, _failed in checks if value is None)
    if unverified and q.strict_filters:
        return Verdict.UNVERIFIED, unverified
    return Verdict.VISIBLE, unverified


def classify(clip: Clip, provider_rank: int, q: SearchQuery) -> Candidate:
    if clip.unusable_reason is not None:
        return Candidate(clip, provider_rank, Verdict.FILTERED, ())
    if q.exclude_ai_generated and Caveat.AI_GENERATED in clip.license.caveats:
        return Candidate(clip, provider_rank, Verdict.FILTERED, ())
    verdict = license_verdict(clip.license, q)
    if verdict is not Verdict.VISIBLE:
        return Candidate(clip, provider_rank, verdict, ())
    verdict, unverified = metadata_verdict(clip, q)
    return Candidate(clip, provider_rank, verdict, unverified)


def _normalise_title(title: str) -> str:
    return " ".join(_TOKEN_RE.findall(unicodedata.normalize("NFKC", title).casefold()))


def dedupe_key(clip: Clip) -> tuple[MediaType, str, float] | None:
    """Media type, normalised title and rounded duration of a video; ``None`` for an image or an unknown duration.

    Images have no such key: a title and an aspect ratio ("Kyiv", 3:2) are shared by many different photos.
    """
    if clip.media_type is not MediaType.VIDEO or clip.duration_s is None:
        return None
    return clip.media_type, _normalise_title(clip.title), round(clip.duration_s)


def page_identity(clip: Clip) -> str | None:
    """The clip's landing page without its scheme, ``www.``, fragment, trailing slash or percent-encoding.

    On a file repository this is the canonical file name. ``None`` for a site root or an unparseable URL.
    """
    parts = split_url(clip.page_url)
    path = unquote(parts.path).replace(" ", "_").rstrip("/")
    if not parts.netloc or not (path or parts.query):
        return None
    return f"{parts.netloc.lower().removeprefix('www.')}{path}?{parts.query}"


def _image_pages(clips: Iterable[Clip]) -> dict[tuple[str, str], str]:
    """The landing page that identifies each image, by ``(source, clip_id)``; parsed once per clip.

    A page that one source gives for several images identifies none of them and is left out.
    """
    pages = {(c.source, c.clip_id): page for c in clips if c.media_type is MediaType.IMAGE and (page := page_identity(c)) is not None}
    uses = Counter((source, page) for (source, _clip_id), page in pages.items())
    ambiguous = {page for (_source, page), count in uses.items() if count > 1}
    return {key: page for key, page in pages.items() if page not in ambiguous}


def _same_shape(a: Clip, b: Clip) -> bool:
    """False only when both frame sizes are known and their aspect ratios differ (another crop)."""
    if not (a.width and a.height and b.width and b.height):
        return True
    return math.isclose(a.width / a.height, b.width / b.height, rel_tol=ASPECT_TOLERANCE)


def _same_item(kept: Clip, candidate: Clip, pages: Mapping[tuple[str, str], str]) -> bool:
    if kept.media_type is not candidate.media_type:
        return False
    if candidate.media_type is MediaType.IMAGE:
        if kept.source == candidate.source:
            return kept.clip_id == candidate.clip_id
        page = pages.get((candidate.source, candidate.clip_id))
        return page is not None and page == pages.get((kept.source, kept.clip_id)) and _same_shape(kept, candidate)
    key, other = dedupe_key(candidate), dedupe_key(kept)
    if key is None or other is None or key[1] != other[1]:
        return False
    return abs((kept.duration_s or 0.0) - (candidate.duration_s or 0.0)) <= DUPLICATE_TOLERANCE_S


def _keep_order(c: Candidate) -> tuple[int, int, str, str]:
    return (-c.clip.license.confidence.rank(), c.provider_rank, c.clip.source, c.clip.clip_id)


def dedupe(candidates: Sequence[Candidate]) -> tuple[list[Candidate], list[Candidate]]:
    """Merge visible duplicates of the same media type. Returns ``(kept, duplicates)``.

    Videos: same normalised title, durations within 1 s. Images need an identity: the same source and id, or two sources
    that give the same landing page (and no other crop).

    Only visible candidates take part, so a hidden duplicate can never displace a visible one. The survivor has the
    higher license confidence, then the lower provider rank, then the smaller ``(source, clip_id)``.
    """
    pages = _image_pages(c.clip for c in candidates)
    survivors: list[Candidate] = []
    duplicates: list[Candidate] = []
    for candidate in sorted((c for c in candidates if c.verdict is Verdict.VISIBLE), key=_keep_order):
        is_duplicate = any(_same_item(kept.clip, candidate.clip, pages) for kept in survivors)
        (duplicates if is_duplicate else survivors).append(candidate)
    dropped = {id(c) for c in duplicates}
    return [c for c in candidates if id(c) not in dropped], [c for c in candidates if id(c) in dropped]


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.casefold())


def bm25_scores(query: str, docs: Sequence[str]) -> list[float]:
    tokenised = [_tokens(doc) for doc in docs]
    terms = set(_tokens(query))
    if not tokenised or not terms:
        return [0.0] * len(docs)
    average = sum(len(doc) for doc in tokenised) / len(tokenised) or 1.0
    frequency = Counter(term for doc in tokenised for term in set(doc) if term in terms)
    scores = []
    for doc in tokenised:
        counts = Counter(doc)
        score = 0.0
        for term in terms:
            tf = counts[term]
            if tf:
                idf = math.log(1 + (len(tokenised) - frequency[term] + 0.5) / (frequency[term] + 0.5))
                score += idf * tf * (_BM25_K1 + 1) / (tf + _BM25_K1 * (1 - _BM25_B + _BM25_B * len(doc) / average))
        scores.append(score)
    return scores


def rank(candidates: Sequence[Candidate], query: str) -> list[Candidate]:
    """Reciprocal-rank fusion over native ranks; BM25 over title and description breaks ties, then ``(source, clip_id)``."""
    texts = [f"{c.clip.title} {c.clip.description or ''}" for c in candidates]
    bm25 = bm25_scores(query, texts)
    order = sorted(
        range(len(candidates)),
        key=lambda i: (-1.0 / (RRF_K + candidates[i].provider_rank), -bm25[i], candidates[i].clip.source, candidates[i].clip.clip_id),
    )
    return [candidates[i] for i in order]


def to_hit(c: Candidate) -> SearchHit:
    clip = c.clip
    title = clip.title if len(clip.title) <= TITLE_MAX else clip.title[: TITLE_MAX - 1] + "…"
    lic = clip.license
    return SearchHit(
        source=clip.source,
        clip_id=clip.clip_id,
        media_type=clip.media_type,
        title=title,
        duration_s=clip.duration_s,
        width=clip.width,
        height=clip.height,
        license=LicenseSummary(id=lic.id, commercial_use=lic.commercial_use, confidence=lic.confidence, caveats=tuple(sorted(lic.caveats))),
        page_url=clip.page_url,
        thumbnail_url=clip.thumbnail_url,
        origin=clip.origin,
        unverified_filters=c.unverified,
    )
