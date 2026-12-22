import asyncio
import email.utils
import json
import logging
import random
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx
from pydantic import JsonValue

from openfootage import __version__
from openfootage.cache import TTLCache
from openfootage.config import Settings
from openfootage.errors import ErrorCode, ProviderError
from openfootage.http import HttpClient, HttpStatusError, Politeness, create_client, retry_delay, user_agent

URL = "https://api.example.org/search"
POLITE = Politeness(max_concurrency=2, min_interval_s=0.0, timeout_s=5.0)


class FakeTime:
    """A clock and a sleep that advances it, so retry and spacing tests never really wait."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_http(fake: FakeTime, *, cache: TTLCache[str, bytes] | None = None) -> HttpClient:
    return HttpClient(create_client(Settings()), cache=cache, rng=random.Random(1), sleep=fake.sleep, clock=fake.clock)


def make_cache() -> TTLCache[str, bytes]:
    return TTLCache(ttl_s=60, max_bytes=1_000_000, size_of=len)


def test_user_agent_without_contact() -> None:
    assert user_agent(Settings()) == f"openfootage/{__version__} (+https://github.com/o-avdieiev/openfootage)"


def test_user_agent_with_contact() -> None:
    ua = user_agent(Settings(contact="ops@example.org"))
    assert ua == f"openfootage/{__version__} (+https://github.com/o-avdieiev/openfootage; ops@example.org)"


async def test_client_does_not_follow_redirects(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(URL).respond(302, headers={"Location": "https://elsewhere.example/"})
    client = create_client(Settings(provider_timeout_s=3))
    assert client.follow_redirects is False
    assert client.headers["User-Agent"].startswith("openfootage/")
    response = await client.get(URL)
    assert response.status_code == 302
    await client.aclose()


async def test_get_json_success_sends_params_and_user_agent(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL, params={"q": "moon", "page": "2"}).respond(200, json={"ok": True})
    body = await make_http(FakeTime()).get_json("p", POLITE, URL, params={"q": "moon", "page": 2})
    assert body == {"ok": True}
    assert route.calls.last.request.headers["User-Agent"].startswith("openfootage/")


async def test_retry_on_503_then_success(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200, json=[1])])
    fake = FakeTime()
    assert await make_http(fake).get_json("p", POLITE, URL) == [1]
    assert route.call_count == 2
    assert len(fake.sleeps) == 1


async def test_retry_on_connect_error_then_success(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(URL).mock(side_effect=[httpx.ConnectError("boom"), httpx.Response(200, json={})])
    assert await make_http(FakeTime()).get_json("p", POLITE, URL) == {}


async def test_read_timeout_gives_upstream_timeout(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderError) as exc:
        await make_http(FakeTime()).get_json("p", POLITE, URL)
    assert exc.value.code is ErrorCode.UPSTREAM_TIMEOUT
    assert route.call_count == 3


async def test_retry_after_seconds_honoured(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(URL).mock(side_effect=[httpx.Response(429, headers={"Retry-After": "3"}), httpx.Response(200, json={})])
    fake = FakeTime()
    await make_http(fake).get_json("p", POLITE, URL)
    assert fake.sleeps == [3.0]


async def test_retry_after_http_date(respx_mock: respx.MockRouter) -> None:
    when = email.utils.format_datetime(datetime.now(UTC) + timedelta(seconds=10), usegmt=True)
    respx_mock.get(URL).mock(side_effect=[httpx.Response(503, headers={"Retry-After": when}), httpx.Response(200, json={})])
    fake = FakeTime()
    await make_http(fake).get_json("p", POLITE, URL)
    assert 8.0 <= fake.sleeps[0] <= 10.5


async def test_retry_after_beyond_deadline_raises_rate_limited(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(429, headers={"Retry-After": "30"})
    fake = FakeTime()
    with pytest.raises(ProviderError) as exc:
        await make_http(fake).get_json("p", POLITE, URL, deadline=fake.now + 5)
    assert exc.value.code is ErrorCode.RATE_LIMITED
    assert fake.sleeps == []
    assert route.call_count == 1


async def test_jitter_beyond_deadline_raises_original_error(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(URL).respond(503)
    fake = FakeTime()
    with pytest.raises(ProviderError) as exc:
        await make_http(fake).get_json("p", POLITE, URL, deadline=fake.now)
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR


async def test_no_retry_on_404(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(404, json={"reason": "nope"})
    with pytest.raises(HttpStatusError) as exc:
        await make_http(FakeTime()).get_json("p", POLITE, URL)
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR
    assert exc.value.status == 404
    assert exc.value.body is None
    assert "404" in exc.value.model_message()
    assert route.call_count == 1


async def test_error_body_is_delivered_on_request(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(URL).respond(507, json={"error": "[DEEP_PAGING] too deep"})
    with pytest.raises(HttpStatusError) as exc:
        await make_http(FakeTime()).get_json("p", POLITE, URL, error_body=True)
    assert exc.value.status == 507
    assert exc.value.body == {"error": "[DEEP_PAGING] too deep"}


async def test_error_body_that_is_not_json_is_none(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(URL).respond(400, text="<html>")
    with pytest.raises(HttpStatusError) as exc:
        await make_http(FakeTime()).get_json("p", POLITE, URL, error_body=True)
    assert exc.value.body is None


async def test_unexpected_redirect_is_upstream_error(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(URL).respond(301, headers={"Location": "https://x.example/"})
    with pytest.raises(HttpStatusError) as exc:
        await make_http(FakeTime()).get_json("p", POLITE, URL)
    assert exc.value.status == 301


async def test_gives_up_after_two_retries(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(503)
    fake = FakeTime()
    with pytest.raises(ProviderError) as exc:
        await make_http(fake).get_json("p", POLITE, URL)
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR
    assert route.call_count == 3
    assert len(fake.sleeps) == 2


async def test_invalid_json_is_upstream_error(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(200, text="<html>not json</html>")
    with pytest.raises(ProviderError) as exc:
        await make_http(FakeTime()).get_json("p", POLITE, URL)
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR
    assert route.call_count == 1


async def test_semaphore_limits_concurrency() -> None:
    active = 0
    peak = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return httpx.Response(200, json={})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    http = HttpClient(client)
    polite = Politeness(max_concurrency=2, min_interval_s=0.0, timeout_s=5.0)
    await asyncio.gather(*(http.get_json("p", polite, f"https://x.example/{i}") for i in range(6)))
    assert peak == 2


async def test_min_interval_spacing(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(URL).respond(200, json={})
    fake = FakeTime()
    http = make_http(fake)
    polite = Politeness(max_concurrency=1, min_interval_s=0.5, timeout_s=5.0)
    for page in range(3):
        await http.get_json("p", polite, URL, params={"page": page})
    assert fake.sleeps == [0.5, 0.5]
    fake.now += 10
    await http.get_json("p", polite, URL, params={"page": 9})
    assert fake.sleeps == [0.5, 0.5]


async def test_get_json_cache_hit_skips_network(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(200, json={"n": 1})
    http = make_http(FakeTime(), cache=make_cache())
    assert await http.get_json("p", POLITE, URL, params={"q": "a"}) == {"n": 1}
    assert await http.get_json("p", POLITE, URL, params={"q": "a"}) == {"n": 1}
    assert route.call_count == 1
    await http.get_json("p", POLITE, URL, params={"q": "b"})
    assert route.call_count == 2


async def test_cache_key_ignores_deadline(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(200, json={})
    fake = FakeTime()
    http = make_http(fake, cache=make_cache())
    await http.get_json("p", POLITE, URL, deadline=fake.now + 5)
    await http.get_json("p", POLITE, URL, deadline=fake.now + 50)
    assert route.call_count == 1


async def test_errors_not_cached(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).mock(side_effect=[httpx.Response(404), httpx.Response(200, json={"ok": 1})])
    http = make_http(FakeTime(), cache=make_cache())
    with pytest.raises(ProviderError):
        await http.get_json("p", POLITE, URL)
    assert await http.get_json("p", POLITE, URL) == {"ok": 1}
    assert route.call_count == 2


def _no_error_key(body: object) -> bool:
    return not (isinstance(body, dict) and "error" in body)


async def test_http_200_error_body_not_cached(respx_mock: respx.MockRouter) -> None:
    busy = {"error": {"code": "cirrussearch-too-busy-error", "info": "Search is currently too busy."}}
    route = respx_mock.get(URL).mock(side_effect=[httpx.Response(200, json=busy), httpx.Response(200, json={"query": {"pages": []}})])
    http = make_http(FakeTime(), cache=make_cache())
    body = await http.get_json("p", POLITE, URL, params={"q": "x"}, accept=_no_error_key)
    assert body == {"query": {"pages": []}}
    assert route.call_count == 2
    assert await http.get_json("p", POLITE, URL, params={"q": "x"}, accept=_no_error_key) == {"query": {"pages": []}}
    assert route.call_count == 2


async def test_rejected_body_raises_upstream_error_after_retries(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(200, json={"error": {"code": "cirrussearch-too-busy-error"}})
    fake = FakeTime()
    http = make_http(fake, cache=make_cache())
    with pytest.raises(ProviderError) as exc:
        await http.get_json("p", POLITE, URL, accept=_no_error_key)
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR
    assert route.call_count == 3
    with pytest.raises(ProviderError):
        await http.get_json("p", POLITE, URL, accept=_no_error_key)
    assert route.call_count == 6


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"error": {"code": "cirrussearch-too-busy-error", "info": "Search is currently too busy."}}, "cirrussearch-too-busy-error"),
        ({"error": "DEEP_PAGING error: too deep"}, "DEEP_PAGING error: too deep"),
        ({"status": 503, "exception": "Service unavailable"}, "status 503: Service unavailable"),
        ({"error": {"info": "only info"}}, "only info"),
        (["not", "an", "object"], "unexpected body"),
        ({"error": {}, "exception": "boom"}, "(boom)"),
        ({"other": 1}, "unexpected body"),
        ({"error": "x" * 200}, "x" * 79 + "…"),
    ],
)
async def test_rejected_body_warning_names_upstream_reason(respx_mock: respx.MockRouter, body: object, reason: str) -> None:
    respx_mock.get(URL).respond(200, json=body)
    http = make_http(FakeTime())
    with pytest.raises(ProviderError) as exc:
        await http.get_json("p", POLITE, URL, accept=lambda b: False)
    assert reason in exc.value.model_message()


def test_retry_delay_full_jitter_bounds() -> None:
    rng = random.Random(7)
    for attempt in range(6):
        delay = retry_delay(attempt, None, base_s=0.5, cap_s=4.0, rng=rng)
        assert 0 <= delay <= min(4.0, 0.5 * 2**attempt)


def test_retry_delay_parses_retry_after() -> None:
    rng = random.Random(0)
    assert retry_delay(0, "7", base_s=0.5, cap_s=4.0, rng=rng) == 7.0
    past = email.utils.format_datetime(datetime.now(UTC) - timedelta(seconds=30), usegmt=True)
    assert retry_delay(0, past, base_s=0.5, cap_s=4.0, rng=rng) == 0.0
    assert 0 <= retry_delay(0, "soon", base_s=0.5, cap_s=4.0, rng=rng) <= 0.5
    assert 0 <= retry_delay(0, "-5", base_s=0.5, cap_s=4.0, rng=rng) <= 0.5


# --- v0.2: headers, per-call TTL and POST ------------------------------------------------------------------------

HEADER_SECRET = "HEADER-S3CR3T-0123"


async def test_headers_are_sent_but_not_part_of_the_cache_key(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(200, json={"ok": 1})
    cache = make_cache()
    http = make_http(FakeTime(), cache=cache)
    await http.get_json("p", POLITE, URL, params={"q": "a"}, headers={"Authorization": HEADER_SECRET})
    assert route.calls.last.request.headers["Authorization"] == HEADER_SECRET
    assert route.calls.last.request.headers["User-Agent"].startswith("openfootage/")
    await http.get_json("p", POLITE, URL, params={"q": "a"}, headers={"Authorization": "other"})
    assert route.call_count == 1
    assert all(HEADER_SECRET not in key for key in cache.stored_keys())


async def test_header_values_never_logged_or_in_errors(respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture) -> None:
    respx_mock.get(URL).mock(side_effect=[httpx.Response(503), httpx.Response(503), httpx.Response(503)])
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ProviderError) as exc:
        await make_http(FakeTime()).get_json("p", POLITE, URL, headers={"x-api-key": HEADER_SECRET})
    assert HEADER_SECRET not in exc.value.model_message()
    assert HEADER_SECRET not in caplog.text
    respx_mock.reset()
    respx_mock.get(URL).respond(401, json={"error": HEADER_SECRET})
    with pytest.raises(HttpStatusError) as status_exc:
        await make_http(FakeTime()).get_json("p", POLITE, URL, headers={"x-api-key": HEADER_SECRET})
    assert HEADER_SECRET not in str(status_exc.value)
    assert HEADER_SECRET not in caplog.text


async def test_cache_ttl_override_zero_never_caches(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(200, json={"ok": 1})
    cache = make_cache()
    http = make_http(FakeTime(), cache=cache)
    await http.get_json("p", POLITE, URL, cache_ttl_s=0)
    await http.get_json("p", POLITE, URL, cache_ttl_s=0)
    assert route.call_count == 2
    assert len(cache) == 0


async def test_cache_ttl_override_zero_ignores_an_existing_entry(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(200, json={"ok": 1})
    http = make_http(FakeTime(), cache=make_cache())
    await http.get_json("p", POLITE, URL)
    await http.get_json("p", POLITE, URL, cache_ttl_s=0)
    assert route.call_count == 2


async def test_cache_ttl_override_longer_than_global(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(200, json={"ok": 1})
    clock = [0.0]
    cache: TTLCache[str, bytes] = TTLCache(ttl_s=60, max_bytes=1_000_000, size_of=len, clock=lambda: clock[0])
    http = make_http(FakeTime(), cache=cache)
    await http.get_json("p", POLITE, URL, cache_ttl_s=86_400)
    clock[0] = 3600.0
    await http.get_json("p", POLITE, URL, cache_ttl_s=86_400)
    assert route.call_count == 1


async def test_cache_ttl_override_cannot_enable_globally_disabled_cache(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(URL).respond(200, json={"ok": 1})
    cache: TTLCache[str, bytes] = TTLCache(ttl_s=0, max_bytes=1_000_000, size_of=len)
    http = make_http(FakeTime(), cache=cache)
    await http.get_json("p", POLITE, URL, cache_ttl_s=86_400)
    await http.get_json("p", POLITE, URL, cache_ttl_s=86_400)
    assert route.call_count == 2


async def test_post_json_sends_body_and_headers(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.post(URL).respond(200, json={"data": []})
    body: JsonValue = {"queries": [{"type": "queryText", "value": "whale"}], "page": {"max": 10, "offset": 0}}
    result = await make_http(FakeTime()).post_json("p", POLITE, URL, json_body=body, headers={"X-Test": "1"})
    assert result == {"data": []}
    request = route.calls.last.request
    assert request.method == "POST"
    assert json.loads(request.content) == body
    assert request.headers["Content-Type"] == "application/json"
    assert request.headers["X-Test"] == "1"
    assert request.headers["User-Agent"].startswith("openfootage/")


async def test_post_json_cache_key_includes_body(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.post(URL).mock(side_effect=lambda request: httpx.Response(200, json=json.loads(request.content)))
    http = make_http(FakeTime(), cache=make_cache())
    assert await http.post_json("p", POLITE, URL, json_body={"q": "a"}) == {"q": "a"}
    assert await http.post_json("p", POLITE, URL, json_body={"q": "b"}) == {"q": "b"}
    assert await http.post_json("p", POLITE, URL, json_body={"q": "a"}) == {"q": "a"}
    assert route.call_count == 2


async def test_post_json_does_not_share_cache_with_get(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(URL).respond(200, json={"via": "get"})
    respx_mock.post(URL).respond(200, json={"via": "post"})
    http = make_http(FakeTime(), cache=make_cache())
    assert await http.get_json("p", POLITE, URL) == {"via": "get"}
    assert await http.post_json("p", POLITE, URL, json_body=None) == {"via": "post"}


async def test_post_json_retries_and_accept(respx_mock: respx.MockRouter) -> None:
    fake = FakeTime()
    route = respx_mock.post(URL).mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json={"error": "busy"}), httpx.Response(200, json={"data": [1]})]
    )
    http = make_http(fake, cache=make_cache())
    result = await http.post_json("p", POLITE, URL, json_body={"q": 1}, accept=lambda body: isinstance(body, dict) and "data" in body)
    assert result == {"data": [1]}
    assert route.call_count == 3
    assert len(fake.sleeps) == 2


async def test_post_json_status_error_and_ttl_zero(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.post(URL).respond(200, json={"data": []})
    cache = make_cache()
    http = make_http(FakeTime(), cache=cache)
    await http.post_json("p", POLITE, URL, json_body={"q": 1}, cache_ttl_s=0)
    await http.post_json("p", POLITE, URL, json_body={"q": 1}, cache_ttl_s=0)
    assert route.call_count == 2
    assert len(cache) == 0
    respx_mock.reset()
    respx_mock.post(URL).respond(500)
    with pytest.raises(HttpStatusError) as exc:
        await http.post_json("p", POLITE, URL, json_body={"q": 2})
    assert exc.value.status == 500


async def test_post_json_logs_method(respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture) -> None:
    respx_mock.post(URL).respond(200, json={})
    caplog.set_level(logging.DEBUG, logger="openfootage")
    await make_http(FakeTime()).post_json("p", POLITE, URL + "?api_key=TOPSECRET", json_body={})
    assert "POST https://api.example.org/search?api_key=REDACTED" in caplog.text
    assert "TOPSECRET" not in caplog.text


# --- v0.3: form POST (OAuth client-credentials tokens) -------------------------------------------------------------


async def test_post_form_sends_urlencoded_body_and_is_never_cached(respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    route = respx_mock.post(URL).respond(200, json={"access_token": "tok-123", "expires_in": 3600})
    cache = make_cache()
    http = make_http(FakeTime(), cache=cache)
    form = {"grant_type": "client_credentials", "client_id": "id-abc", "client_secret": "secret-xyz"}
    result = await http.post_form("p", POLITE, URL, form=form, deadline=None, accept=lambda body: isinstance(body, dict))
    assert result == {"access_token": "tok-123", "expires_in": 3600}
    await http.post_form("p", POLITE, URL, form=form)
    assert route.call_count == 2
    assert len(cache) == 0
    request = route.calls.last.request
    assert request.method == "POST"
    assert request.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert dict(httpx.QueryParams(request.content.decode())) == form
    for secret in ("secret-xyz", "id-abc", "tok-123"):
        assert secret not in caplog.text


async def test_post_form_retries_and_raises_status_errors(respx_mock: respx.MockRouter) -> None:
    fake = FakeTime()
    route = respx_mock.post(URL).mock(side_effect=[httpx.Response(503), httpx.Response(200, json={"access_token": "t"})])
    http = make_http(fake)
    assert await http.post_form("p", POLITE, URL, form={"a": "b"}) == {"access_token": "t"}
    assert route.call_count == 2
    respx_mock.reset()
    respx_mock.post(URL).respond(401, json={"error": "invalid_client"})
    with pytest.raises(HttpStatusError) as exc:
        await http.post_form("p", POLITE, URL, form={"a": "b"}, error_body=True)
    assert exc.value.status == 401
    assert exc.value.body == {"error": "invalid_client"}


def test_request_repr_hides_form_and_headers() -> None:
    from openfootage.http import _Request

    request = _Request(
        "POST", URL + "?client_secret=s3cr3t", None, None, {"Authorization": "Bearer tok"}, None, False, form={"client_secret": "s3cr3t"}
    )
    assert repr(request) == f"_Request(POST {URL}?client_secret=REDACTED)"
