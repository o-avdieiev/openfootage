"""Secret redaction for URLs and free text. Imports nothing internal so every module can use it."""

import logging
import re
from typing import Final
from urllib.parse import unquote_plus

SECRET_PARAMS: Final = frozenset({"key", "api_key", "apikey", "token", "access_token", "wskey", "x-api-key", "client_id", "client_secret"})
REDACTED: Final = "REDACTED"

_URL_RE: Final = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_PAIR_RE: Final = re.compile(r"(?<![\w-])(" + "|".join(sorted(SECRET_PARAMS, key=len, reverse=True)) + r")=([^&\s\"'<>#]+)", re.IGNORECASE)


def _redact_query(query: str) -> str:
    parts = []
    for segment in query.split("&"):
        name, sep, _value = segment.partition("=")
        if sep and unquote_plus(name).lower() in SECRET_PARAMS:
            segment = f"{name}={REDACTED}"
        parts.append(segment)
    return "&".join(parts)


def redact_url(url: str) -> str:
    """Replace the values of secret query parameters with ``REDACTED``; everything else is kept byte for byte."""
    base, qmark, rest = url.partition("?")
    if not qmark:
        return url
    query, hash_, fragment = rest.partition("#")
    return f"{base}?{_redact_query(query)}{hash_}{fragment}"


def redact_text(text: str) -> str:
    """Redact URL-looking substrings and bare ``key=value`` secret pairs inside free text."""
    text = _URL_RE.sub(lambda m: redact_url(m.group(0)), text)
    return _PAIR_RE.sub(lambda m: f"{m.group(1)}={REDACTED}", text)


# Third-party loggers that log full request URLs (query strings, so query-borne API keys, included).
HTTP_LIBRARY_LOGGERS: Final = ("httpx", "httpcore")


class RedactingFilter(logging.Filter):
    """Render the record and redact secrets from it before any handler sees it."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_text(record.getMessage())
        record.args = None
        return True


def install_library_log_redaction() -> None:
    """Attach a ``RedactingFilter`` to the HTTP library loggers (idempotent), whatever logging the host app configured."""
    for name in HTTP_LIBRARY_LOGGERS:
        library_logger = logging.getLogger(name)
        if not any(isinstance(existing, RedactingFilter) for existing in library_logger.filters):
            library_logger.addFilter(RedactingFilter())
