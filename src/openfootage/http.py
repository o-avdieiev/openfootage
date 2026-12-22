"""Shared HTTP layer: User-Agent, per-provider politeness, retries with jitter, native-request cache and safe redirects."""

import asyncio
import email.utils
import json
import logging
import random
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final
from urllib.parse import SplitResult, urlsplit

import httpx
from pydantic import JsonValue

from openfootage import __version__
from openfootage.cache import TTLCache, json_body_digest, request_key
from openfootage.config import Settings
from openfootage.errors import ErrorCode, ProviderError
from openfootage.redact import install_library_log_redaction, redact_url

logger = logging.getLogger(__name__)

PROJECT_URL: Final = "https://github.com/o-avdieiev/openfootage"
MAX_RETRIES: Final = 2
RETRY_STATUSES: Final = frozenset({429, 502, 503, 504})
REDIRECT_STATUSES: Final = frozenset({301, 302, 303, 307, 308})
RETRY_BASE_S: Final = 0.5
RETRY_CAP_S: Final = 4.0
REASON_MAX: Final = 80
ERROR_TEXT_MAX: Final = 500


def user_agent(settings: Settings) -> str:
    contact = f"; {settings.contact}" if settings.contact else ""
    return f"openfootage/{__version__} (+{PROJECT_URL}{contact})"


def create_client(settings: Settings) -> httpx.AsyncClient:
    # httpx logs every request URL at INFO; query-borne API keys must not reach any handler the host app installed.
    install_library_log_redaction()
    # Redirects are followed manually (see stream_download) so every hop can be checked against an allowlist.
    return httpx.AsyncClient(
        follow_redirects=False,
        headers={"User-Agent": user_agent(settings)},
        timeout=httpx.Timeout(settings.provider_timeout_s),
    )


def host_allowed(url: httpx.URL, suffixes: Sequence[str]) -> bool:
    """HTTPS only, and the host equals a suffix or ends with ``"." + suffix``."""
    if url.scheme != "https":
        return False
    host = url.host.lower()
    return any(host == suffix or host.endswith("." + suffix) for suffix in (s.lower() for s in suffixes))


def parse_url(url: str | None) -> httpx.URL | None:
    """``url`` parsed, or ``None`` when it is empty or malformed.

    Media URLs come from item metadata, so one bad link must cost one item, not the whole search. ``host`` is read here
    because httpx decodes IDNA labels lazily.
    """
    if not url:
        return None
    try:
        parsed = httpx.URL(url.strip())
        _ = parsed.host
    except (httpx.InvalidURL, ValueError):  # ValueError covers IDNA errors
        return None
    return parsed


def split_url(url: str | None) -> SplitResult:
    """``urlsplit`` for untrusted URLs: every part is empty when the URL is malformed."""
    if url is None or parse_url(url) is None:
        return SplitResult("", "", "", "", "")
    try:
        return urlsplit(url.strip())
    except ValueError:
        return SplitResult("", "", "", "", "")


def url_allowed(url: str | None, suffixes: Sequence[str]) -> bool:
    """:func:`host_allowed` for a URL string; a malformed URL is never allowed."""
    parsed = parse_url(url)
    return parsed is not None and host_allowed(parsed, suffixes)


def prefix_allowed(url: httpx.URL, prefixes: Sequence[str]) -> bool:
    """Whether ``url`` is under one of ``prefixes`` (``https://<exact host>/<path>/``), for hosts many parties share.

    Subdomains, ports, user info and paths that could climb out of the prefix (``..``, double encoding) never match.
    """
    path = url.path  # percent-decoded once
    if url.scheme != "https" or url.userinfo or url.port is not None or ".." in path.split("/") or "%" in path or "\\" in path:
        return False
    return f"https://{url.host.lower()}{path}".startswith(tuple(prefixes))


@dataclass(frozen=True)
class Politeness:
    max_concurrency: int
    min_interval_s: float
    timeout_s: float


class HttpStatusError(ProviderError):
    """A non-retryable HTTP status; ``body`` (parsed JSON) and ``text`` are filled when the caller asked for the body.

    Compare ``text`` with known messages only. It is upstream text, so it is never shown or logged.
    """

    def __init__(self, *, source: str, status: int, url: str, body: JsonValue | None = None, text: str = "") -> None:
        self.status = status
        self.body = body
        self.text = text
        super().__init__(ErrorCode.UPSTREAM_ERROR, source=source, status=status, detail=f"HTTP {status} from {redact_url(url)}")


def retry_delay(attempt: int, retry_after: str | None, *, base_s: float, cap_s: float, rng: random.Random) -> float:
    """Delay before retry ``attempt`` (0-based): ``Retry-After`` when parseable, else full jitter."""
    if retry_after is not None:
        value = retry_after.strip()
        if value.isdigit():
            return float(value)
        try:
            when = email.utils.parsedate_to_datetime(value)
        except (TypeError, ValueError):
            when = None
        if when is not None:
            return max(0.0, (when - datetime.now(UTC)).total_seconds())
    return rng.uniform(0, min(cap_s, base_s * 2**attempt))


def _short(value: object) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= REASON_MAX else text[: REASON_MAX - 1] + "…"


def error_reason(body: JsonValue) -> str:
    """The upstream's own reason from an error body served with HTTP 200 (error code, message or status)."""
    if not isinstance(body, dict):
        return "unexpected body"
    error = body.get("error")
    if isinstance(error, dict):
        code = error.get("code") or error.get("info")
        if code:
            return _short(code)
    elif error:
        return _short(error)
    status, exception = body.get("status"), body.get("exception")
    if status is not None or exception:
        return _short(": ".join(str(part) for part in (f"status {status}" if status is not None else None, exception) if part))
    return "unexpected body"


@dataclass
class _Lane:
    semaphore: asyncio.Semaphore
    lock: asyncio.Lock
    next_slot: float = 0.0


@dataclass(frozen=True)
class _Request:
    method: str
    url: str
    params: Mapping[str, str | int] | None
    json_body: JsonValue
    headers: Mapping[str, str] | None
    accept: Callable[[JsonValue], bool] | None
    error_body: bool
    form: Mapping[str, str] | None = None

    def __repr__(self) -> str:
        # Never show header values (API keys) or the body in a repr.
        return f"_Request({self.method} {redact_url(self.url)})"


@dataclass(frozen=True)
class _Retryable:
    error: ProviderError
    retry_after: str | None


class HttpClient:
    """Per-provider politeness, retry and native-request cache around one shared AsyncClient."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        cache: TTLCache[str, bytes] | None = None,
        rng: random.Random | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.client = client
        self._cache = cache
        self._rng = rng or random.Random()
        self._sleep = sleep
        self._clock = clock
        self._lanes: dict[str, _Lane] = {}

    def _lane(self, provider_id: str, politeness: Politeness) -> _Lane:
        lane = self._lanes.get(provider_id)
        if lane is None:
            lane = _Lane(asyncio.Semaphore(politeness.max_concurrency), asyncio.Lock())
            self._lanes[provider_id] = lane
        return lane

    async def _wait_for_slot(self, lane: _Lane, politeness: Politeness) -> None:
        async with lane.lock:
            now = self._clock()
            if lane.next_slot > now:
                await self._sleep(lane.next_slot - now)
                now = self._clock()
            lane.next_slot = now + politeness.min_interval_s

    async def _attempt(self, provider_id: str, politeness: Politeness, request: _Request) -> tuple[JsonValue, bytes] | _Retryable:
        url, params, accept = request.url, request.params, request.accept
        full = httpx.URL(url).copy_merge_params(params) if params else httpx.URL(url)
        shown = redact_url(str(full))
        lane = self._lane(provider_id, politeness)
        async with lane.semaphore:
            await self._wait_for_slot(lane, politeness)
            # Header values (where some sources carry API keys) are never logged.
            logger.debug("%s %s", request.method, shown)
            try:
                response = await self.client.request(
                    request.method,
                    url,
                    params=params,
                    json=request.json_body if request.method == "POST" and request.form is None else None,
                    data=request.form,
                    headers=request.headers,
                    timeout=politeness.timeout_s,
                )
            except httpx.TimeoutException:
                seconds = round(politeness.timeout_s)
                return _Retryable(ProviderError(ErrorCode.UPSTREAM_TIMEOUT, source=provider_id, seconds=seconds), None)
            except httpx.TransportError as exc:
                error = ProviderError(ErrorCode.UPSTREAM_ERROR, source=provider_id, detail=f"{type(exc).__name__} for {shown}")
                return _Retryable(error, None)
        status = response.status_code
        if status in RETRY_STATUSES:
            code = ErrorCode.RATE_LIMITED if status == 429 else ErrorCode.UPSTREAM_ERROR
            error = ProviderError(code, source=provider_id, status=status, detail=f"HTTP {status} from {shown}")
            return _Retryable(error, response.headers.get("Retry-After"))
        if not 200 <= status < 300:
            body: JsonValue | None = None
            text = ""
            if request.error_body:
                text = response.content[:ERROR_TEXT_MAX].decode("utf-8", "replace")
                try:
                    body = json.loads(response.content)
                except ValueError:
                    body = None
            raise HttpStatusError(source=provider_id, status=status, url=shown, body=body, text=text)
        try:
            parsed: JsonValue = json.loads(response.content)
        except ValueError:
            raise ProviderError(ErrorCode.UPSTREAM_ERROR, source=provider_id, detail=f"invalid JSON from {shown}") from None
        if accept is not None and not accept(parsed):
            detail = f"error response ({error_reason(parsed)}) from {shown}"
            return _Retryable(ProviderError(ErrorCode.UPSTREAM_ERROR, source=provider_id, detail=detail), None)
        return parsed, response.content

    async def get_json(
        self,
        provider_id: str,
        politeness: Politeness,
        url: str,
        *,
        params: Mapping[str, str | int] | None = None,
        deadline: float | None = None,
        accept: Callable[[JsonValue], bool] | None = None,
        error_body: bool = False,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: float | None = None,
        refresh: bool = False,
    ) -> JsonValue:
        """GET a JSON document with politeness, retries and caching.

        A 2xx body is cached only when ``accept`` approves it. A rejected body (an error served with HTTP 200)
        is retried from the network like a 503 and finally raised as ``UPSTREAM_ERROR``.

        ``headers`` are sent with the request but are never logged and never part of the cache key (header-borne API
        keys). ``cache_ttl_s`` overrides the cache TTL for this request: ``0`` never reads or stores the cache (sources
        whose terms forbid storing responses); a positive value replaces the global TTL unless caching is disabled.
        ``refresh`` skips the cached answer but stores the new one, for answers that carry short-lived URLs.
        """
        request = _Request("GET", url, params, None, headers, accept, error_body)
        key = request_key(provider_id, url, params)
        return await self._request(provider_id, politeness, request, key, deadline, cache_ttl_s, refresh=refresh)

    async def post_json(
        self,
        provider_id: str,
        politeness: Politeness,
        url: str,
        *,
        json_body: JsonValue,
        params: Mapping[str, str | int] | None = None,
        deadline: float | None = None,
        accept: Callable[[JsonValue], bool] | None = None,
        error_body: bool = False,
        headers: Mapping[str, str] | None = None,
        cache_ttl_s: float | None = None,
    ) -> JsonValue:
        """POST a JSON body and parse a JSON answer, for search APIs that take the query as a body.

        Same politeness, retries, ``accept``, header and TTL rules as :meth:`get_json`; the cache key adds a SHA-256
        digest of the canonical JSON body. Providers must guard documented server limits themselves (for example a
        source that answers HTTP 500 past its paging cap): retries here do not know them.
        """
        request = _Request("POST", url, params, json_body, headers, accept, error_body)
        key = request_key(provider_id, url, params, body_digest=json_body_digest(json_body))
        return await self._request(provider_id, politeness, request, key, deadline, cache_ttl_s)

    async def post_form(
        self,
        provider_id: str,
        politeness: Politeness,
        url: str,
        *,
        form: Mapping[str, str],
        deadline: float | None = None,
        accept: Callable[[JsonValue], bool] | None = None,
        error_body: bool = False,
        headers: Mapping[str, str] | None = None,
    ) -> JsonValue:
        """POST an ``application/x-www-form-urlencoded`` body and parse a JSON answer (OAuth token endpoints).

        Never cached, and neither the form nor the answer is ever logged (they carry client secrets and tokens). Same
        politeness, retries and ``accept`` rules as :meth:`get_json`.
        """
        request = _Request("POST", url, None, None, headers, accept, error_body, form=dict(form))
        return await self._request(provider_id, politeness, request, "", deadline, 0)

    async def _request(
        self,
        provider_id: str,
        politeness: Politeness,
        request: _Request,
        key: str,
        deadline: float | None,
        cache_ttl_s: float | None,
        *,
        refresh: bool = False,
    ) -> JsonValue:
        use_cache = self._cache is not None and (cache_ttl_s is None or cache_ttl_s > 0)
        if self._cache is not None and use_cache and not refresh:
            cached = self._cache.get(key)
            if cached is not None:
                result: JsonValue = json.loads(cached)
                return result
        attempt = 0
        while True:
            outcome = await self._attempt(provider_id, politeness, request)
            if not isinstance(outcome, _Retryable):
                parsed, raw = outcome
                if self._cache is not None and use_cache:
                    self._cache.put(key, raw, ttl_s=cache_ttl_s)
                return parsed
            if attempt >= MAX_RETRIES:
                raise outcome.error
            delay = retry_delay(attempt, outcome.retry_after, base_s=RETRY_BASE_S, cap_s=RETRY_CAP_S, rng=self._rng)
            if deadline is not None and self._clock() + delay > deadline:
                if outcome.retry_after is not None or outcome.error.code is ErrorCode.RATE_LIMITED:
                    raise ProviderError(ErrorCode.RATE_LIMITED, source=provider_id) from None
                raise outcome.error
            logger.info("retrying %s request in %.2f s: %s", provider_id, delay, outcome.error.model_message())
            await self._sleep(delay)
            attempt += 1

    def stream_download(
        self,
        provider_id: str,
        politeness: Politeness,
        url: str,
        *,
        allowed_suffixes: Sequence[str],
        redirect_prefixes: Sequence[str] = (),
        headers: Mapping[str, str] | None = None,
        max_redirects: int = 5,
    ) -> AbstractAsyncContextManager[httpx.Response]:
        """Open a streamed GET, following redirects manually; every hop must be HTTPS on an allowed host.

        A redirect (never ``url`` itself) may also lead to one of ``redirect_prefixes``; see :func:`prefix_allowed`.
        ``headers`` go only to the host and port of ``url``: the first redirect elsewhere drops them for good. They are
        never logged.
        """
        return self._stream(provider_id, politeness, url, allowed_suffixes, redirect_prefixes, headers, max_redirects)

    @asynccontextmanager
    async def _stream(
        self,
        provider_id: str,
        politeness: Politeness,
        url: str,
        allowed_suffixes: Sequence[str],
        redirect_prefixes: Sequence[str],
        headers: Mapping[str, str] | None,
        max_redirects: int,
    ) -> AsyncIterator[httpx.Response]:
        current = parse_url(url)
        if current is None:
            raise ProviderError(ErrorCode.DOWNLOAD_FAILED, source=provider_id, detail="malformed URL")
        origin = (current.host, current.port)
        for hop in range(max_redirects + 1):
            if not host_allowed(current, allowed_suffixes) and not (hop and prefix_allowed(current, redirect_prefixes)):
                raise ProviderError(ErrorCode.HOST_NOT_ALLOWED, source=provider_id, host=f"{current.scheme}://{current.host}")
            if (current.host, current.port) != origin:
                headers = None
            await self._wait_for_slot(self._lane(provider_id, politeness), politeness)
            logger.debug("GET (stream) %s", redact_url(str(current)))
            try:
                response = await self.client.send(self.client.build_request("GET", current, headers=headers), stream=True)
            except (httpx.HTTPError, httpx.InvalidURL, UnicodeError) as exc:
                # httpx parses a redirect's Location itself, so a malformed host (IDNAError is a UnicodeError) lands here.
                raise ProviderError(ErrorCode.DOWNLOAD_FAILED, source=provider_id, detail=type(exc).__name__) from None
            if response.status_code in REDIRECT_STATUSES:
                location = response.headers.get("Location")
                await response.aclose()
                if not location:
                    raise ProviderError(ErrorCode.DOWNLOAD_FAILED, source=provider_id, detail="redirect without a Location header")
                try:
                    target = parse_url(str(current.join(location)))
                except (httpx.InvalidURL, ValueError):
                    target = None
                if target is None:
                    raise ProviderError(ErrorCode.DOWNLOAD_FAILED, source=provider_id, detail="redirect to a malformed URL")
                current = target
                continue
            if response.status_code >= 400:
                await response.aclose()
                raise ProviderError(ErrorCode.DOWNLOAD_FAILED, source=provider_id, detail=f"HTTP {response.status_code}")
            try:
                yield response
            finally:
                await response.aclose()
            return
        raise ProviderError(ErrorCode.DOWNLOAD_FAILED, source=provider_id, detail=f"more than {max_redirects} redirects")
