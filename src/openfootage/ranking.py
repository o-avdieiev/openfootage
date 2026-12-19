"""Filters, dedupe and rank fusion. Pure functions; nothing here knows which provider a clip came from."""

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from openfootage.models import Clip, FilterName, License, LicenseSummary, SearchHit, SearchQuery

RRF_K: Final = 60
TITLE_MAX: Final = 120
DUPLICATE_TOLERANCE_S: Final = 1.0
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


def metadata_verdict(clip: Clip, q: SearchQuery) -> tuple[Verdict, tuple[FilterName, ...]]:
    """A known value that fails hides the clip; an unknown value passes but is reported, unless ``strict_filters``."""
    checks: list[tuple[FilterName, float | None, bool]] = []
    if q.min_height is not None:
        checks.append((FilterName.MIN_HEIGHT, clip.height, clip.height is not None and clip.height < q.min_height))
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
    verdict = license_verdict(clip.license, q)
    if verdict is not Verdict.VISIBLE:
        return Candidate(clip, provider_rank, verdict, ())
    verdict, unverified = metadata_verdict(clip, q)
    return Candidate(clip, provider_rank, verdict, unverified)


def _normalise_title(title: str) -> str:
    return " ".join(_TOKEN_RE.findall(unicodedata.normalize("NFKC", title).casefold()))


def dedupe_key(clip: Clip) -> tuple[str, int] | None:
    """Normalised title and rounded duration; ``None`` when the duration is unknown (such clips are never merged)."""
    if clip.duration_s is None:
        return None
    return _normalise_title(clip.title), round(clip.duration_s)


def _keep_order(c: Candidate) -> tuple[int, int, str, str]:
    return (-c.clip.license.confidence.rank(), c.provider_rank, c.clip.source, c.clip.clip_id)


def dedupe(candidates: Sequence[Candidate]) -> tuple[list[Candidate], list[Candidate]]:
    """Merge visible duplicates (same normalised title, durations within 1 s). Returns ``(kept, duplicates)``.

    Only visible candidates take part, so a hidden duplicate can never displace a visible one. The survivor has the
    higher license confidence, then the lower provider rank, then the smaller ``(source, clip_id)``.
    """
    survivors: list[Candidate] = []
    duplicates: list[Candidate] = []
    for candidate in sorted((c for c in candidates if c.verdict is Verdict.VISIBLE), key=_keep_order):
        key = dedupe_key(candidate.clip)
        is_duplicate = key is not None and any(
            dedupe_key(kept.clip) is not None
            and _normalise_title(kept.clip.title) == key[0]
            and abs((kept.clip.duration_s or 0.0) - (candidate.clip.duration_s or 0.0)) <= DUPLICATE_TOLERANCE_S
            for kept in survivors
        )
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
        title=title,
        duration_s=clip.duration_s,
        height=clip.height,
        license=LicenseSummary(
            id=lic.id, commercial_use=lic.commercial_use, confidence=lic.confidence, attribution_text=lic.attribution_text
        ),
        page_url=clip.page_url,
        thumbnail_url=clip.thumbnail_url,
        origin=clip.origin,
        unverified_filters=c.unverified,
    )
