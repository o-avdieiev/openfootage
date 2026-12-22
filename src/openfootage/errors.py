"""Error codes with model-facing messages, and the warning model used for partial failures."""

import string
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from pydantic import BaseModel, ConfigDict

from openfootage.redact import redact_text


class ErrorCode(StrEnum):
    INVALID_ARGUMENT = "invalid_argument"
    INVALID_CURSOR = "invalid_cursor"
    UNKNOWN_SOURCE = "unknown_source"
    SOURCE_DISABLED = "source_disabled"
    MISSING_API_KEY = "missing_api_key"
    API_KEY_REJECTED = "api_key_rejected"
    CLIP_NOT_FOUND = "clip_not_found"
    RENDITION_NOT_FOUND = "rendition_not_found"
    UPSTREAM_ERROR = "upstream_error"
    UPSTREAM_TIMEOUT = "upstream_timeout"
    RATE_LIMITED = "rate_limited"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    DEEP_PAGING_LIMIT = "deep_paging_limit"
    SOURCE_GAVE_UP = "source_gave_up"
    HOST_NOT_ALLOWED = "host_not_allowed"
    DOWNLOAD_TOO_LARGE = "download_too_large"
    DOWNLOAD_BAD_CONTENT = "download_bad_content"
    DOWNLOAD_FAILED = "download_failed"
    PROVIDER_LOAD_FAILED = "provider_load_failed"
    LICENSE_FLAG_MISSING = "license_flag_missing"
    INTERNAL = "internal"


@dataclass(frozen=True)
class ErrorSpec:
    message: str
    retryable: bool


ERROR_SPECS: Final[Mapping[ErrorCode, ErrorSpec]] = MappingProxyType(
    {
        ErrorCode.INVALID_ARGUMENT: ErrorSpec("Invalid argument: {detail}", retryable=False),
        ErrorCode.INVALID_CURSOR: ErrorSpec(
            "The cursor is invalid or belongs to a different query. Repeat the search without a cursor.", retryable=False
        ),
        ErrorCode.UNKNOWN_SOURCE: ErrorSpec("Unknown source '{source}'. Call list_sources to see the available sources.", retryable=False),
        ErrorCode.SOURCE_DISABLED: ErrorSpec(
            "Source '{source}' is disabled ({reason}). Call list_sources to see the enabled sources.", retryable=False
        ),
        ErrorCode.MISSING_API_KEY: ErrorSpec("Source '{source}' needs an API key in the environment variable {env_var}.", retryable=False),
        ErrorCode.API_KEY_REJECTED: ErrorSpec("Source '{source}' rejected the API key in {env_var}; check the key.", retryable=False),
        ErrorCode.CLIP_NOT_FOUND: ErrorSpec("Clip '{clip_id}' was not found in source '{source}'.", retryable=False),
        ErrorCode.RENDITION_NOT_FOUND: ErrorSpec(
            "Rendition '{rendition}' is not available for this clip in source '{source}'. "
            "Use a rendition id from get_clip_details, or 'best' or 'smallest'.",
            retryable=False,
        ),
        ErrorCode.UPSTREAM_ERROR: ErrorSpec("Source '{source}' returned an error: {detail}", retryable=True),
        ErrorCode.UPSTREAM_TIMEOUT: ErrorSpec("Source '{source}' did not answer within {seconds} s.", retryable=True),
        ErrorCode.RATE_LIMITED: ErrorSpec("Source '{source}' is rate-limiting requests; try again later.", retryable=True),
        ErrorCode.DEADLINE_EXCEEDED: ErrorSpec(
            "Source '{source}' was still running when the search deadline passed; its results are missing from this page.",
            retryable=True,
        ),
        ErrorCode.DEEP_PAGING_LIMIT: ErrorSpec(
            "Source '{source}' cannot page deeper into these results; refine the query to see more.", retryable=False
        ),
        ErrorCode.SOURCE_GAVE_UP: ErrorSpec(
            "Source '{source}' failed repeatedly and was dropped from this result set; search again later to include it.",
            retryable=True,
        ),
        ErrorCode.HOST_NOT_ALLOWED: ErrorSpec(
            "Refused to download from '{host}': not an allowed host for source '{source}'.", retryable=False
        ),
        ErrorCode.DOWNLOAD_TOO_LARGE: ErrorSpec("The download exceeds the size limit of {max_bytes} bytes.", retryable=False),
        ErrorCode.DOWNLOAD_BAD_CONTENT: ErrorSpec("The downloaded content is not a video file: {detail}", retryable=False),
        ErrorCode.DOWNLOAD_FAILED: ErrorSpec("The download failed: {detail}", retryable=True),
        ErrorCode.PROVIDER_LOAD_FAILED: ErrorSpec("Provider '{source}' could not be loaded: {detail}", retryable=False),
        ErrorCode.LICENSE_FLAG_MISSING: ErrorSpec(
            "Source '{source}' returned {count} results that do not say whether they are free or premium, so they are hidden "
            "and nothing from this source is usable. The source's API may have changed; use other sources.",
            retryable=False,
        ),
        ErrorCode.INTERNAL: ErrorSpec("An internal error occurred. Check the server log for details.", retryable=False),
    }
)


class SourceWarning(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    code: ErrorCode
    source: str | None
    message: str


class _Lenient(dict[str, object]):
    def __missing__(self, key: str) -> str:
        return "unknown"


class OpenFootageError(Exception):
    """An error with a stable code and a message written for the calling model."""

    def __init__(self, code: ErrorCode, *, source: str | None = None, **context: str | int) -> None:
        self.code = code
        self.source = source
        self.context: dict[str, str | int] = dict(context)
        super().__init__(self.model_message())

    def model_message(self) -> str:
        values = _Lenient(self.context)
        if self.source is not None:
            values.setdefault("source", self.source)
        rendered = string.Formatter().vformat(ERROR_SPECS[self.code].message, (), values)
        return redact_text(rendered)

    @property
    def retryable(self) -> bool:
        return ERROR_SPECS[self.code].retryable

    def to_warning(self) -> SourceWarning:
        return SourceWarning(code=self.code, source=self.source, message=self.model_message())


class ProviderError(OpenFootageError):
    """Raised by providers; the service turns it into a warning instead of failing the search."""
