"""In-memory TTL cache bounded by total size, used for native upstream requests."""

import hashlib
import json
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable, Mapping
from typing import Generic, TypeVar

from openfootage.redact import SECRET_PARAMS, redact_url

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class TTLCache(Generic[K, V]):
    def __init__(self, *, ttl_s: float, max_bytes: int, size_of: Callable[[V], int], clock: Callable[[], float] = time.monotonic) -> None:
        self._ttl_s = ttl_s
        self._max_bytes = max_bytes
        self._size_of = size_of
        self._clock = clock
        self._entries: OrderedDict[K, tuple[float, int, V]] = OrderedDict()
        self.total_bytes = 0

    def __len__(self) -> int:
        return len(self._entries)

    def _remove(self, key: K) -> None:
        _expires, size, _value = self._entries.pop(key)
        self.total_bytes -= size

    def get(self, key: K) -> V | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        expires, _size, value = entry
        if self._clock() >= expires:
            self._remove(key)
            return None
        self._entries.move_to_end(key)
        return value

    def stored_keys(self) -> tuple[K, ...]:
        """Stored keys, least recently used first (expired entries included until they are next read)."""
        return tuple(self._entries)

    def put(self, key: K, value: V, ttl_s: float | None = None) -> None:
        """Store ``value``, evicting least recently used entries until the size bound holds.

        ``ttl_s`` overrides the cache-wide TTL for this entry (``0`` = do not store); it never stores anything when the
        cache-wide TTL is ``0`` (caching disabled by the user).
        """
        if key in self._entries:
            self._remove(key)
        ttl = self._ttl_s if ttl_s is None else ttl_s
        size = self._size_of(value)
        if self._ttl_s <= 0 or ttl <= 0 or size > self._max_bytes:
            return
        self._entries[key] = (self._clock() + ttl, size, value)
        self.total_bytes += size
        while self.total_bytes > self._max_bytes:
            self._remove(next(iter(self._entries)))


def request_key(provider_id: str, url: str, params: Mapping[str, str | int] | None, *, body_digest: str | None = None) -> str:
    """Cache key for a native request: provider, redacted URL and sorted, redacted parameters. Nothing time-dependent.

    Request headers (where header-borne API keys travel) are never part of the key. A POST adds ``body_digest``.
    """
    items = sorted((name, "REDACTED" if name.lower() in SECRET_PARAMS else str(value)) for name, value in (params or {}).items())
    parts: list[object] = [provider_id, redact_url(url), items]
    if body_digest is not None:
        parts.append(body_digest)
    return json.dumps(parts, separators=(",", ":"))


def json_body_digest(body: object) -> str:
    """``POST:sha256:<hex>`` of the canonical JSON (sorted keys, compact) of a request body."""
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "POST:sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
