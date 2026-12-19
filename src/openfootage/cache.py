"""In-memory TTL cache bounded by total size, used for native upstream requests."""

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

    def put(self, key: K, value: V) -> None:
        """Store ``value``, evicting least recently used entries until the size bound holds."""
        if key in self._entries:
            self._remove(key)
        size = self._size_of(value)
        if self._ttl_s <= 0 or size > self._max_bytes:
            return
        self._entries[key] = (self._clock() + self._ttl_s, size, value)
        self.total_bytes += size
        while self.total_bytes > self._max_bytes:
            self._remove(next(iter(self._entries)))


def request_key(provider_id: str, url: str, params: Mapping[str, str | int] | None) -> str:
    """Cache key for a native request: provider, redacted URL and sorted, redacted parameters. Nothing time-dependent."""
    items = sorted((name, "REDACTED" if name.lower() in SECRET_PARAMS else str(value)) for name, value in (params or {}).items())
    return json.dumps([provider_id, redact_url(url), items], separators=(",", ":"))
