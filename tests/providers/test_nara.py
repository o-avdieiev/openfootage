import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import JsonValue

from openfootage.cache import TTLCache
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, create_client
from openfootage.models import Caveat, Confidence, License, MediaType, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS, nara
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.providers.nara import NaraProvider
from openfootage.registry import Registry
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "nara"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "nara"
SEARCH = "https://catalog.archives.gov/api/v2/records/search"
SEARCH_Q = r"^https://catalog\.archives\.gov/api/v2/records/search\?(?:.*&)?q="
SEARCH_ID = r"^https://catalog\.archives\.gov/api/v2/records/search\?(?:.*&)?naId_is="
TEST_KEY = "nara-test-key-not-real-7f3a"
ENV_VAR = "OPENFOOTAGE_NARA_API_KEY"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def keyed_settings() -> Settings:
    return Settings(nara_api_key=TEST_KEY)  # type: ignore[arg-type]  # pydantic converts str to SecretStr


async def _no_sleep(_seconds: float) -> None:
    return None


def make(settings: Settings | None = None, cache: TTLCache[str, bytes] | None = None) -> NaraProvider:
    settings = settings or keyed_settings()
    return NaraProvider(HttpClient(create_client(settings), cache=cache, sleep=_no_sleep), settings)


def search_request(offset: int = 0, size: int = 10, query: str = "apollo", media_type: MediaType = MediaType.VIDEO) -> ProviderSearch:
    return ProviderSearch(
        query=query, offset=offset, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=media_type
    )


def synthetic_page(first: int, count: int, total: int) -> Any:  # noqa: ANN401 - edited freely in tests
    """A page of ``count`` minimal unrestricted video records numbered from ``first``."""
    template = load("details_100000001.json")["body"]["hits"]["hits"][0]
    hits = []
    for naid in range(first, first + count):
        hit = json.loads(json.dumps(template))
        hit["_source"]["record"]["naId"] = naid
        hits.append(hit)
    return {"body": {"hits": {"total": {"value": total, "relation": "eq"}, "hits": hits}}}


class TestNaraContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return NaraProvider(http, settings)

    def settings(self) -> Settings:
        return keyed_settings()

    def search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_moving_images.json")
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_moving_images.json")
        hits = body["body"]["hits"]["hits"][:3]
        hits.append({"_id": "broken", "_source": {"record": {"title": "no naId"}}})
        body["body"]["hits"]["hits"] = hits
        return body, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_100000009.json"))
        return "100000009"

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__regex=SEARCH_Q).mock(return_value=response)

    def image_search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_photographs.json")
        return result

    def image_details_fixture(self, respx_mock: respx.MockRouter) -> str:
        respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_100000101.json"))
        return "100000101"

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        first, start = divmod(offset, size)
        pages = [first + 1] if start == 0 else [first + 1, first + 2]
        common = {"q": "apollo", "typeOfMaterials": "Moving Images", "availableOnline": "true", "limit": str(size)}
        return [{**common, "page": str(p)} for p in pages]

    def error_200_fixture(self) -> JsonValue:
        result: JsonValue = load("error_200.json")
        return result

    def deep_paging_response(self) -> httpx.Response:
        # Synthetic: the provider never requests past page * limit = 10,000, so this answer is never reached.
        return httpx.Response(400, json={"message": "Result window is too large"})

    def rejected_key_response(self) -> httpx.Response:
        return httpx.Response(403, json=load("error_forbidden_403.json"))

    async def test_http_200_error_body_not_cached(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        """NARA forbids storing API content, so nothing is cached at all: every search goes to the network."""
        route = self.route_search(respx_mock, httpx.Response(200, json=self.error_200_fixture()))
        with pytest.raises(OpenFootageError):
            await provider.search(self.request(provider.info))
        route.return_value = httpx.Response(200, json=self.search_fixture())
        failed_calls = route.call_count
        assert (await provider.search(self.request(provider.info))).clips
        await provider.search(self.request(provider.info))
        assert route.call_count == failed_calls + 2


# --- search ---------------------------------------------------------------------------------------------------------


async def test_search_maps_fields(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(url__regex=SEARCH_Q).respond(200, json=load("search_moving_images.json"))
    page = await make().search(search_request())
    assert page.native_count == len(page.clips) == 10
    assert page.total == 1834
    assert page.exhausted is False
    clip = page.clips[0]
    assert clip.clip_id == "100000001"
    assert clip.title == "Army Signal Corps footage of a field hospital"
    assert clip.page_url == "https://catalog.archives.gov/id/100000001"
    assert clip.creator == "Department of the Army. Office of the Chief Signal Officer. 1917-1964"
    assert clip.date == "1945-06-12"
    assert clip.description == "Synthetic description of army signal corps footage of a field hospital."
    assert clip.thumbnail_url == "https://nara-media-001.s3.amazonaws.com/arcmedia/media/thumbnails/100000001.jpg"
    assert clip.unusable_reason is None
    assert clip.duration_s is None and clip.height is None
    request = route.calls.last.request
    assert request.headers["x-api-key"] == TEST_KEY
    assert request.url.params["typeOfMaterials"] == "Moving Images"
    assert request.url.params["availableOnline"] == "true"


async def test_search_dates_keep_only_known_precision(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_Q).respond(200, json=load("search_moving_images.json"))
    clips = {c.clip_id: c for c in (await make().search(search_request())).clips}
    assert clips["100000002"].date == "1945"
    assert clips["100000009"].date == "1952-03"


async def test_records_without_allowlisted_video_are_unusable(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_Q).respond(200, json=load("search_moving_images.json"))
    clips = {c.clip_id: c for c in (await make().search(search_request())).clips}
    assert clips["100000007"].unusable_reason == "no online video file"
    assert clips["100000008"].unusable_reason == "video file is not on an allowlisted host"
    assert clips["100000006"].unusable_reason is None  # .m4v counts as video


async def test_bad_ids_and_shapes_become_unusable_placeholders(respx_mock: respx.MockRouter) -> None:
    body = synthetic_page(100, 2, 4)
    hits = body["body"]["hits"]["hits"]
    hits.append({"_source": {"record": {"naId": 0, "title": "zero id"}}})
    hits.append("not a hit")
    respx_mock.get(url__regex=SEARCH_Q).respond(200, json=body)
    page = await make().search(search_request())
    assert page.native_count == len(page.clips) == 4
    assert [c.unusable_reason for c in page.clips[2:]] == ["unusable record", "unusable record"]


async def test_search_paging_across_two_native_pages(respx_mock: respx.MockRouter) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        number = int(request.url.params["page"])
        return httpx.Response(200, json=synthetic_page(1000 + (number - 1) * 3, 3, 100))

    route = respx_mock.get(url__regex=SEARCH_Q).mock(side_effect=respond)
    page = await make().search(search_request(offset=1, size=3))
    assert [c.clip_id for c in page.clips] == ["1001", "1002", "1003"]
    assert page.exhausted is False
    assert [c.request.url.params["page"] for c in route.calls] == ["1", "2"]


async def test_last_page_by_total_is_exhausted(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_Q).respond(200, json=synthetic_page(1, 10, 10))
    page = await make().search(search_request(size=10))
    assert page.native_count == 10
    assert page.exhausted


async def test_page_size_is_capped(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(url__regex=SEARCH_Q).respond(200, json=load("search_empty.json"))
    await make().search(search_request(size=500))
    assert route.calls.last.request.url.params["limit"] == "100"


async def test_deep_paging_is_never_requested(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(url__regex=SEARCH_Q).respond(200, json=load("search_empty.json"))
    page = await make().search(search_request(offset=10_000, size=100))
    assert page.exhausted
    assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]
    assert not route.calls


async def test_missing_total_is_none(respx_mock: respx.MockRouter) -> None:
    body = synthetic_page(1, 2, 2)
    del body["body"]["hits"]["total"]
    respx_mock.get(url__regex=SEARCH_Q).respond(200, json=body)
    page = await make().search(search_request())
    assert page.total is None
    assert page.exhausted


@pytest.mark.parametrize("body", [{"body": {"hits": {"hits": "nope"}}}, {"body": "nope"}, [1, 2]])
async def test_wrong_shapes_raise_upstream_error(respx_mock: respx.MockRouter, body: JsonValue) -> None:
    respx_mock.get(url__regex=SEARCH_Q).respond(200, json=body)
    with pytest.raises(OpenFootageError) as exc:
        await make().search(search_request())
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR


async def test_no_response_is_cached(respx_mock: respx.MockRouter) -> None:
    cache: TTLCache[str, bytes] = TTLCache(ttl_s=600, max_bytes=8 * 1024**2, size_of=len)
    route = respx_mock.get(url__regex=SEARCH_Q).respond(200, json=load("search_moving_images.json"))
    provider = make(cache=cache)
    await provider.search(search_request())
    await provider.search(search_request())
    respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_100000001.json"))
    await provider.details("100000001")
    assert route.call_count == 2
    assert list(cache.stored_keys()) == []


# --- errors ---------------------------------------------------------------------------------------------------------


async def test_html_page_instead_of_json_explains_the_key(respx_mock: respx.MockRouter) -> None:
    # Recorded 2026-12-19: without a key, or with a wrong one, CloudFront serves the catalog's HTML page with HTTP 200.
    respx_mock.get(url__regex=SEARCH_Q).respond(200, text='<!doctype html><html lang="en"><head></head></html>')
    with pytest.raises(OpenFootageError) as exc:
        await make().search(search_request())
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR
    assert ENV_VAR in exc.value.model_message()


@pytest.mark.parametrize("status", [401, 403])
async def test_rejected_key(respx_mock: respx.MockRouter, status: int) -> None:
    respx_mock.get(url__regex=SEARCH_Q).respond(status, json=load("error_forbidden_403.json"))
    with pytest.raises(OpenFootageError) as exc:
        await make().search(search_request())
    assert exc.value.code is ErrorCode.API_KEY_REJECTED
    assert exc.value.context["env_var"] == ENV_VAR


@pytest.mark.parametrize("message", ["Limit Exceeded", "Monthly quota exceeded"])
async def test_over_quota_403_is_rate_limited(respx_mock: respx.MockRouter, message: str) -> None:
    respx_mock.get(url__regex=SEARCH_Q).respond(403, json={"message": message})
    with pytest.raises(OpenFootageError) as exc:
        await make().search(search_request())
    assert exc.value.code is ErrorCode.RATE_LIMITED


async def test_quota_429_is_rate_limited(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_Q).respond(429, json=load("error_quota_429.json"))
    provider = make()
    with pytest.raises(OpenFootageError) as exc:
        await provider.search(search_request())
    assert exc.value.code is ErrorCode.RATE_LIMITED


async def test_other_status_passes_through(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_Q).respond(400, json={"message": "Bad Request"})
    with pytest.raises(OpenFootageError) as exc:
        await make().search(search_request())
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR
    assert exc.value.context["status"] == 400


async def test_key_never_logged(respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    respx_mock.get(url__regex=SEARCH_Q).respond(200, json=load("search_moving_images.json"))
    await make().search(search_request())
    assert TEST_KEY not in caplog.text
    assert "api_key" not in repr(make())


# --- details and downloads ------------------------------------------------------------------------------------------


async def test_details_renditions(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_100000009.json"))
    details = await make().details("100000009")
    assert route.calls.last.request.url.params["naId_is"] == "100000009"
    assert route.calls.last.request.headers["x-api-key"] == TEST_KEY
    # The http:// duplicate of reel 1 is upgraded to HTTPS and dropped as a repeat.
    assert [(r.id, r.container, r.bytes) for r in details.renditions] == [("file-1", "mp4", 300000000), ("file-2", "mp4", 280000000)]
    assert all(r.url.startswith("https://nara-media-001.s3.amazonaws.com/") for r in details.renditions)
    assert details.clip.license.id == "LicenseRef-openfootage-no-known-restrictions"


async def test_details_of_unknown_id(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("search_empty.json"))
    with pytest.raises(OpenFootageError) as exc:
        await make().details("123")
    assert exc.value.code is ErrorCode.CLIP_NOT_FOUND


async def test_details_ignores_records_with_another_id(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_100000001.json"))
    with pytest.raises(OpenFootageError) as exc:
        await make().details("100000002")
    assert exc.value.code is ErrorCode.CLIP_NOT_FOUND


async def test_resolve_download_best_and_smallest(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_100000009.json"))
    provider = make()
    best = await provider.resolve_download("100000009", "best")
    smallest = await provider.resolve_download("100000009", "smallest")
    assert (best.rendition.id, smallest.rendition.id) == ("file-1", "file-2")
    assert best.suggested_ext == "mp4"


async def test_resolve_download_without_video(respx_mock: respx.MockRouter) -> None:
    body = load("search_moving_images.json")
    body["body"]["hits"]["hits"] = [h for h in body["body"]["hits"]["hits"] if h["_source"]["record"]["naId"] == 100000007]
    respx_mock.get(url__regex=SEARCH_ID).respond(200, json=body)
    provider = make()
    assert (await provider.details("100000007")).renditions == ()
    with pytest.raises(OpenFootageError) as exc:
        await provider.resolve_download("100000007", "best")
    assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND


# --- registry -------------------------------------------------------------------------------------------------------


def _registry(settings: Settings) -> Registry:
    return Registry.load(HttpClient(create_client(settings)), settings, builtins=BUILTIN_PROVIDERS, entry_points=lambda: ())


def test_registry_disables_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    row = next(r for r in _registry(Settings()).sources().sources if r.id == "nara")
    assert row.enabled is False
    assert row.disabled_reason == f"missing API key: set {ENV_VAR}"


def test_registry_enables_with_key() -> None:
    registry = _registry(keyed_settings())
    assert registry.get("nara").enabled is True


def test_info_politeness_and_hosts() -> None:
    info = NaraProvider.info
    assert info.requires_key == ENV_VAR
    assert info.max_concurrency == 1
    assert info.min_interval_s >= 1.0
    assert info.download_host_suffixes == ("nara-media-001.s3.amazonaws.com",)
    assert "not endorsed" in info.license_summary


# --- license goldens ------------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"unrestricted", "restricted_partly", "copyright_note"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    clip = make()._clip(nara._Record.model_validate(case["input"]))
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_unrestricted_is_the_only_commercial_mapping() -> None:
    for path in _golden_cases():
        lic = License.model_validate_json(json.dumps(json.loads(path.read_text(encoding="utf-8"))["expected"]))
        if path.stem == "unrestricted":
            assert lic.commercial_use is True
            assert lic.basis is RightsBasis.AGENCY_POLICY
            assert lic.confidence is Confidence.INFERRED
            assert lic.caveats == {Caveat.NO_ENDORSEMENT, Caveat.MUSIC_RIGHTS}
            assert "NAID 100000001" in lic.attribution_text
        elif path.stem == "image_unrestricted":
            assert lic.commercial_use is True
            assert lic.confidence is Confidence.INFERRED
            assert lic.caveats == {Caveat.NO_ENDORSEMENT, Caveat.PUBLICITY_LIKENESS}
        else:
            assert lic.commercial_use is None, path.stem
            assert lic.basis is RightsBasis.UNKNOWN, path.stem


@pytest.mark.parametrize(
    "use",
    [
        {"status": "unrestricted"},
        {"status": " Unrestricted "},
    ],
)
def test_unrestricted_status_is_matched_loosely(use: dict[str, str]) -> None:
    record = load("details_100000001.json")["body"]["hits"]["hits"][0]["_source"]["record"]
    record["useRestriction"] = use
    assert make()._clip(nara._Record.model_validate(record)).license.commercial_use is True  # type: ignore[union-attr]


@pytest.mark.parametrize(
    "change",
    [
        {"useRestriction": {"status": "Restricted - Fully"}},
        {"useRestriction": {"status": "Unrestricted", "note": "Copyright held by RKO General Inc."}},
        {"useRestriction": {"status": "Unrestricted", "specificUseRestrictions": [{"name": "Service Mark"}]}},
        {"useRestriction": {"status": ""}},
        {"useRestriction": {"note": "No status given"}},
        {"title": "Newsreel (c) 1948 Example Films"},
    ],
)
def test_restrictive_evidence_always_wins(change: dict[str, JsonValue]) -> None:
    record = load("details_100000001.json")["body"]["hits"]["hits"][0]["_source"]["record"]
    record.update(change)
    clip = make()._clip(nara._Record.model_validate(record))
    assert clip is not None
    assert clip.license.basis is RightsBasis.UNKNOWN
    assert clip.license.commercial_use is None


# --- missing key ----------------------------------------------------------------------------------------------------


async def test_missing_key_raises_before_any_request(respx_mock: respx.MockRouter, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    provider = make(Settings())
    for call in (provider.search(search_request()), provider.details("1"), provider.resolve_download("1", "best")):
        with pytest.raises(OpenFootageError) as exc:
            await call
        assert exc.value.code is ErrorCode.MISSING_API_KEY
    assert not respx_mock.calls


# --- helpers --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dates", "expected"),
    [
        ([], None),
        ([{"logicalDate": "1945-01-01"}], None),
        ([{"month": 3}, {"year": 1952, "month": 3, "day": 7}], "1952-03-07"),
        ([{"year": 1952, "day": 7}], "1952"),
    ],
)
def test_dates(dates: list[dict[str, JsonValue]], expected: str | None) -> None:
    assert nara._date([nara._Date.model_validate(d) for d in dates]) == expected


def test_restriction_texts_of_any_shape() -> None:
    use = nara._UseRestriction(specificUseRestrictions=["Copyright", {"name": "Donor Restrictions", "id": 3}, 42])
    assert nara._restriction_texts(use) == ["Copyright", "Donor Restrictions", "42"]


def test_creator_falls_back_and_thumbnail_must_be_allowlisted() -> None:
    record = load("details_100000001.json")["body"]["hits"]["hits"][0]["_source"]["record"]
    record["creators"] = [{"heading": "  ", "creatorType": "Most Recent"}, {"heading": "Predecessor Agency", "creatorType": "Predecessor"}]
    for obj in record["digitalObjects"]:
        obj["thumbnailUrl"] = "https://example.org/thumb.jpg"
    record["digitalObjects"].append({"objectFilename": "no-extension", "objectUrl": "https://nara-media-001.s3.amazonaws.com/x"})
    clip = make()._clip(nara._Record.model_validate(record))
    assert clip is not None
    assert clip.creator == "Predecessor Agency"
    assert clip.thumbnail_url is None
    record["creators"] = []
    record["title"] = " "
    clip = make()._clip(nara._Record.model_validate(record))
    assert clip is not None
    assert (clip.creator, clip.title) == ("National Archives", "NAID 100000001")


# --- images ----------------------------------------------------------------------------------------------------------


def test_supports_video_and_image() -> None:
    assert NaraProvider.info.media_types == frozenset({MediaType.VIDEO, MediaType.IMAGE})


async def test_image_search_asks_for_photographs(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(url__regex=SEARCH_Q).respond(200, json=load("search_photographs.json"))
    page = await make().search(search_request(media_type=MediaType.IMAGE))
    params = route.calls.last.request.url.params
    assert params["typeOfMaterials"] == "Photographs and other Graphic Materials"
    assert params["availableOnline"] == "true"
    assert page.total == 512
    assert page.native_count == len(page.clips) == 8


async def test_image_search_maps_records(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_Q).respond(200, json=load("search_photographs.json"))
    page = await make().search(search_request(media_type=MediaType.IMAGE))
    by_id = {clip.clip_id: clip for clip in page.clips}
    assert [clip.unusable_reason for clip in page.clips] == [
        None,
        None,
        None,
        None,
        "image file is not on an allowlisted host",
        "not an image (moving images record)",
        "no online image file",
        None,
    ]
    for clip in page.clips:
        assert clip.media_type is MediaType.IMAGE
        assert clip.duration_s is None
    photo = by_id["100000101"]
    assert photo.license.id == "LicenseRef-openfootage-no-known-restrictions"
    assert photo.license.confidence is Confidence.INFERRED
    assert Caveat.MUSIC_RIGHTS not in photo.license.caveats
    assert photo.license.caveats == {Caveat.NO_ENDORSEMENT, Caveat.PUBLICITY_LIKENESS}
    assert photo.thumbnail_url == "https://nara-media-001.s3.amazonaws.com/arcmedia/media/thumbnails/100000101-1.jpg"
    assert photo.date == "1969-07-20"
    # Restrictive evidence wins exactly as for video: a Copyright restriction or a notice gives unknown.
    assert by_id["100000102"].license.id == "LicenseRef-openfootage-unknown"
    assert by_id["100000103"].license.id == "LicenseRef-openfootage-unknown"
    assert by_id["100000108"].date == "1944-06"


async def test_image_details_and_downloads(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_100000101.json"))
    provider = make()
    details = await provider.details("100000101")
    assert details.clip.media_type is MediaType.IMAGE
    assert details.clip.duration_s is None
    assert [(r.id, r.container, r.bytes) for r in details.renditions] == [("file-1", "jpg", 2400000), ("file-2", "tif", 48000000)]
    # TIFF is larger but does not render in a browser: best and smallest both pick the JPEG.
    assert (await provider.resolve_download("100000101", "best")).rendition.id == "file-1"
    assert (await provider.resolve_download("100000101", "smallest")).rendition.id == "file-1"
    tif = await provider.resolve_download("100000101", "file-2")
    assert tif.suggested_ext == "tif"


async def test_image_details_infer_type_from_files(respx_mock: respx.MockRouter) -> None:
    body = load("search_photographs.json")
    hits = body["body"]["hits"]["hits"]
    body["body"]["hits"]["hits"] = [h for h in hits if h["_source"]["record"]["naId"] == 100000104]
    del body["body"]["hits"]["hits"][0]["_source"]["record"]["generalRecordsTypes"]
    respx_mock.get(url__regex=SEARCH_ID).respond(200, json=body)
    details = await make().details("100000104")
    assert details.clip.media_type is MediaType.IMAGE
    assert [r.container for r in details.renditions] == ["tif"]
    assert (await make().resolve_download("100000104", "best")).rendition.container == "tif"  # nothing else exists


async def test_video_record_details_stay_video(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load("details_100000001.json"))
    details = await make().details("100000001")
    assert details.clip.media_type is MediaType.VIDEO
    assert [r.container for r in details.renditions] == ["mp4"]  # the still JPG of a film is not a rendition


def test_image_license_golden() -> None:
    case = json.loads((GOLDENS / "image_unrestricted.json").read_text(encoding="utf-8"))
    clip = make()._clip(nara._Record.model_validate(case["input"]))
    assert clip is not None
    assert clip.media_type is MediaType.IMAGE


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        ({"naId": 1}, MediaType.VIDEO),  # nothing to go by: the v0.2 meaning
        ({"naId": 1, "generalRecordsTypes": ["Maps and Charts"]}, MediaType.IMAGE),
        ({"naId": 1, "digitalObjects": [{"objectFilename": "a.mov"}]}, MediaType.VIDEO),
        ({"naId": 1, "digitalObjects": [{"objectFilename": "a.png"}]}, MediaType.IMAGE),
    ],
)
def test_record_media_type(record: dict[str, JsonValue], expected: MediaType) -> None:
    assert nara.record_media_type(nara._Record.model_validate(record)) is expected


async def test_photograph_in_the_video_lane_is_unusable(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(url__regex=SEARCH_Q).respond(200, json=load("details_100000101.json"))
    page = await make().search(search_request())
    (clip,) = page.clips
    assert clip.media_type is MediaType.VIDEO
    assert clip.unusable_reason == "not a video (no moving images)"
