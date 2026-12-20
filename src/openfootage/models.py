"""Shared domain, input and output models."""

import json
from enum import StrEnum
from typing import Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator

from openfootage.errors import SourceWarning

SCHEMA_VERSION: Final = "2"
SIDECAR_SCHEMA: Final = "openfootage.sidecar/2"
# Sidecars written by earlier versions that are still recognised (a /1 sidecar always describes a video).
SIDECAR_SCHEMAS_READ: Final = frozenset({"openfootage.sidecar/1", SIDECAR_SCHEMA})


class MediaType(StrEnum):
    """Kind of item. Audio would add a member, a search lane and a download sniff table."""

    VIDEO = "video"
    IMAGE = "image"


Orientation = Literal["landscape", "portrait", "square"]


class StrictModel(BaseModel):
    """Base for domain and output models."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class InputModel(BaseModel):
    """Base for models built from tool or CLI arguments.

    Always validated in JSON mode with ``strict=True``: JSON arrays are accepted for tuple fields,
    while coercions such as ``"10"`` -> ``10`` are still refused.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")


class RightsBasis(StrEnum):
    US_GOV_WORK = "us-gov-work"
    CC_LICENSE = "cc-license"
    CC0 = "cc0"
    PD_MARK = "pd-mark"
    PD_EXPIRED = "pd-expired"
    PD_UNSPECIFIED = "pd-unspecified"
    RIGHTSSTATEMENTS = "rightsstatements"
    AGENCY_POLICY = "agency-policy"
    UPLOADER_ASSERTED = "uploader-asserted"
    # A stock site's own licence that covers every upload (Pexels License, Pixabay Content License).
    PLATFORM_LICENSE = "platform-license"
    UNKNOWN = "unknown"


class Confidence(StrEnum):
    """How much the license claim can be trusted. Declaration order is the trust order, highest first."""

    EXPLICIT_PER_ITEM = "explicit-per-item"
    SOURCE_DEFAULT = "source-default"
    COLLECTION_DEFAULT = "collection-default"
    UPLOADER_ASSERTED = "uploader-asserted"
    INFERRED = "inferred"
    UNKNOWN = "unknown"

    def rank(self) -> int:
        members = list(type(self))
        return len(members) - 1 - members.index(self)

    def at_least(self, other: "Confidence") -> bool:
        return self.rank() >= other.rank()


class Caveat(StrEnum):
    TRADEMARK_INSIGNIA = "trademark_insignia"
    NO_ENDORSEMENT = "no_endorsement"
    PUBLICITY_LIKENESS = "publicity_likeness"
    THIRD_PARTY_CONTENT = "third_party_content"
    CONTRACTOR_MADE = "contractor_made"
    MUSIC_RIGHTS = "music_rights"
    # A disclosure, not a rights limit: the source flags the item as made with generative AI. Never downgrades.
    AI_GENERATED = "ai_generated"


class Origin(StrEnum):
    BUILTIN = "builtin"
    EXTERNAL = "external"


class License(StrictModel):
    id: str
    url: str | None = None
    version: str | None = None
    basis: RightsBasis
    confidence: Confidence
    commercial_use: bool | None
    derivatives_allowed: bool | None
    attribution_required: bool | None
    share_alike: bool | None
    jurisdiction_note: str | None = None
    caveats: frozenset[Caveat] = frozenset()
    attribution_text: str
    alternatives: tuple["License", ...] = ()
    source_statement: str | None = Field(default=None, max_length=300)


class LicenseSummary(StrictModel):
    """Compact license for a search hit; get_clip_details returns the full license, attribution text included."""

    id: str
    commercial_use: bool | None
    confidence: Confidence
    caveats: tuple[Caveat, ...] = ()


class Rendition(StrictModel):
    id: str
    url: str
    container: str
    width: int | None = None
    height: int | None = None
    bytes: int | None = None
    checksum: str | None = None


class Clip(StrictModel):
    """One item of any media type (the name predates still images). ``duration_s`` is ``None`` for images."""

    source: str
    clip_id: str
    media_type: MediaType = MediaType.VIDEO
    origin: Origin = Origin.BUILTIN
    unusable_reason: str | None = None
    title: str
    description: str | None = None
    duration_s: float | None = None
    width: int | None = None
    height: int | None = None
    thumbnail_url: str | None = None
    page_url: str
    creator: str | None = None
    date: str | None = None
    license: License


class ClipDetails(StrictModel):
    schema_version: str = SCHEMA_VERSION
    clip: Clip
    renditions: tuple[Rendition, ...]


class FilterName(StrEnum):
    MIN_HEIGHT = "min_height"
    MIN_DURATION = "min_duration_s"
    MAX_DURATION = "max_duration_s"
    MIN_WIDTH = "min_width"
    ORIENTATION = "orientation"


class SearchHit(StrictModel):
    source: str
    clip_id: str
    media_type: MediaType
    title: str = Field(max_length=120)
    duration_s: float | None
    width: int | None
    height: int | None
    license: LicenseSummary
    page_url: str
    thumbnail_url: str | None
    origin: Origin
    unverified_filters: tuple[FilterName, ...] = ()


class HiddenCounts(StrictModel):
    non_commercial: int = 0
    unknown_license: int = 0
    low_confidence: int = 0
    filtered: int = 0
    unverified: int = 0
    duplicates: int = 0

    def __add__(self, other: "HiddenCounts") -> "HiddenCounts":
        return HiddenCounts(**{name: getattr(self, name) + getattr(other, name) for name in type(self).model_fields})


class SearchResult(StrictModel):
    schema_version: str = SCHEMA_VERSION
    hits: tuple[SearchHit, ...]
    next_cursor: str | None
    warnings: tuple[SourceWarning, ...] = ()
    hidden: HiddenCounts = HiddenCounts()


class SearchQuery(InputModel):
    query: str = Field(min_length=1, max_length=200)
    sources: tuple[str, ...] | None = None
    commercial_only: bool = True
    include_unknown: bool = False
    min_confidence: Confidence = Confidence.INFERRED
    min_height: int | None = Field(default=None, ge=1, le=8640)
    min_duration_s: float | None = Field(default=None, ge=0)
    max_duration_s: float | None = Field(default=None, gt=0)
    strict_filters: bool = False
    limit: int = Field(default=10, ge=1, le=50)
    cursor: str | None = Field(default=None, max_length=4096)
    # v0.3. The default stays video so existing callers and cursors keep their meaning; ask for images explicitly.
    media_types: tuple[MediaType, ...] = Field(default=(MediaType.VIDEO,), min_length=1, max_length=2)
    min_width: int | None = Field(default=None, ge=1, le=15360)
    orientation: Orientation | None = None
    exclude_ai_generated: bool = True

    @field_validator("media_types")
    @classmethod
    def _unique_media_types(cls, value: tuple[MediaType, ...]) -> tuple[MediaType, ...]:
        if len(set(value)) != len(value):
            raise ValueError("media_types must not repeat a value")
        return value

    @classmethod
    def from_args(cls, **args: object) -> Self:
        return cls.model_validate_json(json.dumps(args), strict=True)


class DownloadResult(StrictModel):
    path: str
    sidecar_path: str
    bytes: int
    sha256: str
    rendition: str
    already_present: bool
    license: License


class SourceInfo(StrictModel):
    id: str
    name: str
    enabled: bool
    disabled_reason: str | None
    origin: Origin
    license_summary: str
    homepage: str
    terms_url: str
    media_types: tuple[MediaType, ...] = (MediaType.VIDEO,)


class SourcesResult(StrictModel):
    sources: tuple[SourceInfo, ...]
    warnings: tuple[SourceWarning, ...] = ()
