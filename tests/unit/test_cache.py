import pytest

from openfootage.cache import TTLCache, request_key


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def make(ttl: float = 10.0, max_bytes: int = 100) -> tuple[TTLCache[str, bytes], FakeClock]:
    clock = FakeClock()
    return TTLCache(ttl_s=ttl, max_bytes=max_bytes, size_of=len, clock=clock), clock


def test_hit_and_miss() -> None:
    cache, _ = make()
    assert cache.get("a") is None
    cache.put("a", b"xyz")
    assert cache.get("a") == b"xyz"


def test_expiry_with_fake_clock() -> None:
    cache, clock = make(ttl=10)
    cache.put("a", b"x")
    clock.now += 9.9
    assert cache.get("a") == b"x"
    clock.now += 0.2
    assert cache.get("a") is None
    assert len(cache) == 0


def test_byte_bound_lru_eviction() -> None:
    cache, _ = make(max_bytes=10)
    cache.put("a", b"1234")
    cache.put("b", b"1234")
    assert cache.get("a") == b"1234"  # a becomes most recently used
    cache.put("c", b"1234")
    assert cache.get("b") is None
    assert cache.get("a") == b"1234"
    assert cache.get("c") == b"1234"
    assert cache.total_bytes == 8


def test_replacing_a_key_updates_size() -> None:
    cache, _ = make(max_bytes=10)
    cache.put("a", b"12345678")
    cache.put("a", b"12")
    assert cache.total_bytes == 2
    cache.put("b", b"12345678")
    assert cache.get("a") == b"12"


def test_oversize_value_not_stored() -> None:
    cache, _ = make(max_bytes=4)
    cache.put("a", b"12")
    cache.put("a", b"12345")
    assert cache.get("a") is None
    assert cache.total_bytes == 0


def test_zero_ttl_disables_cache() -> None:
    cache, _ = make(ttl=0)
    cache.put("a", b"1")
    assert cache.get("a") is None


def test_key_redacts_secrets() -> None:
    key = request_key("p", "https://api.example.org/s?api_key=SECRET", {"key": "S2", "q": "moon"})
    assert "SECRET" not in key
    assert "S2" not in key
    assert "moon" in key


def test_key_sorts_params() -> None:
    a = request_key("p", "https://x.example/s", {"q": "moon", "page": 2})
    b = request_key("p", "https://x.example/s", {"page": 2, "q": "moon"})
    assert a == b
    assert a != request_key("other", "https://x.example/s", {"page": 2, "q": "moon"})
    assert a != request_key("p", "https://x.example/s", {"page": 3, "q": "moon"})
    assert request_key("p", "https://x.example/s", None) == request_key("p", "https://x.example/s", {})


@pytest.mark.parametrize("value", [1, "1"])
def test_key_stringifies_param_values(value: int | str) -> None:
    assert request_key("p", "u", {"page": value}) == request_key("p", "u", {"page": "1"})
