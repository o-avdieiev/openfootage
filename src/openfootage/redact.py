"""Secret redaction for URLs and free text. Imports nothing internal so every module can use it."""

import re
from typing import Final
from urllib.parse import unquote_plus

SECRET_PARAMS: Final = frozenset({"key", "api_key", "apikey", "token", "access_token"})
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
