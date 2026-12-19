import json
import time
from pathlib import Path
from typing import Final

import httpx
import pytest
import respx
from pydantic import JsonValue

from openfootage.cache import TTLCache
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, create_client
from openfootage.licenses import NO_KNOWN_RESTRICTIONS, UNKNOWN
from openfootage.models import Confidence, License, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.providers.loc import ITEM_URL, SEARCH_URL, LocProvider, clip_id_from_url
from openfootage.registry import Registry
from tests.providers.contract import ProviderContract

FIXTURES: Final = Path(__file__).parent.parent / "fixtures" / "loc"
GOLDENS: Final = Path(__file__).parent.parent / "fixtures" / "licenses" / "loc"
PD_FILM: Final = "00694211"
WEBCAST: Final = "2021689967"


def fixture(name: str) -> JsonValue:
    data: JsonValue = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


def route_item(respx_mock: respx.MockRouter, clip_id: str, name: str) -> respx.Route:
    return respx_mock.get(ITEM_URL.format(clip_id=clip_id)).respond(200, json=fixture(name))


async def _no_sleep(_seconds: float) -> None:
    return None


def make_provider(settings: Settings | None = None) -> LocProvider:
    settings = settings or Settings()
    cache: TTLCache[str, bytes] = TTLCache(ttl_s=600, max_bytes=8 * 1024**2, size_of=len)
    return LocProvider(HttpClient(create_client(settings), cache=cache, sleep=_no_sleep), settings)


def search_request(query: str = "apollo", offset: int = 0, size: int = 25) -> ProviderSearch:
    return ProviderSearch(query=query, offset=offset, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60)


class TestLocContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return LocProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        return fixture("search_edison_train.json")

    def empty_fixture(self) -> JsonValue:
        return fixture("search_empty.json")

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        # Six recorded results, one of them an audio-only oral history.
        return fixture("search_apollo_page2.json"), 6

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_item(respx_mock, PD_FILM, "item_00694211.json")
        return PD_FILM

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(SEARCH_URL).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        page, _ = divmod(offset, size)
        return [{"q": "apollo", "fo": "json", "c": str(size), "sp": str(page + 1), "at": "results,pagination"}]

    def error_200_fixture(self) -> JsonValue:
        return fixture("error_503.json")


# --- registry -------------------------------------------------------------------------------------------------------


def _registry(settings: Settings) -> Registry:
    return Registry.load(HttpClient(create_client(settings)), settings, builtins=BUILTIN_PROVIDERS, entry_points=lambda: ())


def test_default_off_in_registry() -> None:
    assert LocProvider.info.default_enabled is False
    registry = _registry(Settings())
    row = next(r for r in registry.sources().sources if r.id == "loc")
    assert row.enabled is False
    assert row.disabled_reason is not None
    assert "OPENFOOTAGE_ENABLED_SOURCES" in row.disabled_reason
    assert "loc" not in registry.resolve_sources(None)
    with pytest.raises(OpenFootageError) as exc:
        registry.get("loc")
    assert exc.value.code is ErrorCode.SOURCE_DISABLED


def test_enabled_via_enabled_sources() -> None:
    registry = _registry(Settings(enabled_sources=("loc",)))
    assert registry.get("loc").enabled is True
    assert registry.resolve_sources(None) == ("loc",)


# --- search ---------------------------------------------------------------------------------------------------------


@pytest.mark.respx(assert_all_mocked=True)
async def test_search_maps_recorded_results(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(200, json=fixture("search_edison_train.json"))
    page = await make_provider().search(search_request("edison train", size=5))
    assert page.native_count == 5
    assert page.exhausted is False
    assert page.total == 108
    clip = next(c for c in page.clips if c.clip_id == PD_FILM)
    assert clip.title == "Freight train"
    assert clip.date == "1898"
    assert clip.page_url == "https://www.loc.gov/item/00694211/"
    assert clip.duration_s == 67
    assert clip.height is None
    assert clip.unusable_reason is None
    assert clip.thumbnail_url is not None
    assert clip.thumbnail_url.startswith("https://tile.loc.gov/")


@pytest.mark.respx(assert_all_mocked=True)
async def test_non_video_result_is_kept_with_unusable_reason(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(200, json=fixture("search_apollo_page2.json"))
    page = await make_provider().search(search_request(size=6))
    assert page.native_count == 6
    assert len(page.clips) == 6
    audio = next(c for c in page.clips if c.clip_id == "afc2001001.00060")
    assert audio.unusable_reason == "not a video (audio, online text)"
    assert [c.clip_id for c in page.clips if c.unusable_reason] == ["afc2001001.00060"]


@pytest.mark.respx(assert_all_mocked=True)
async def test_search_license_is_always_unknown(respx_mock: respx.MockRouter) -> None:
    for name in ("search_edison_train.json", "search_apollo_page2.json"):
        respx_mock.reset()
        respx_mock.get(SEARCH_URL).respond(200, json=fixture(name))
        page = await make_provider().search(search_request(size=6))
        for clip in page.clips:
            assert clip.license.id == UNKNOWN
            assert clip.license.commercial_use is None
            assert clip.license.confidence is Confidence.UNKNOWN


@pytest.mark.respx(assert_all_mocked=True)
async def test_last_page_is_exhausted(respx_mock: respx.MockRouter) -> None:
    body = fixture("search_edison_train.json")
    assert isinstance(body, dict) and isinstance(body["pagination"], dict)
    body["pagination"]["next"] = None
    respx_mock.get(SEARCH_URL).respond(200, json=body)
    page = await make_provider().search(search_request(size=5))
    assert page.exhausted is True
    assert page.native_count == 5


@pytest.mark.respx(assert_all_mocked=True)
async def test_unexpected_shape_is_upstream_error(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(200, json={"items": []})
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().search(search_request())
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR


@pytest.mark.respx(assert_all_mocked=True)
async def test_result_without_item_id_becomes_unusable(respx_mock: respx.MockRouter) -> None:
    body = fixture("search_edison_train.json")
    assert isinstance(body, dict) and isinstance(body["results"], list)
    body["results"].append({"id": "https://www.loc.gov/collections/some-collection/", "title": "A collection"})
    body["results"].append({"title": "no id at all"})
    respx_mock.get(SEARCH_URL).respond(200, json=body)
    page = await make_provider().search(search_request(size=10))
    assert page.native_count == 7
    assert len(page.clips) == 7
    assert [c.unusable_reason for c in page.clips[5:]] == ["not an item record", "not an item record"]


@pytest.mark.respx(assert_all_mocked=True)
async def test_thumbnail_on_foreign_host_is_dropped_and_protocol_relative_is_upgraded(respx_mock: respx.MockRouter) -> None:
    body = fixture("search_edison_train.json")
    assert isinstance(body, dict) and isinstance(body["results"], list)
    first, second = body["results"][0], body["results"][1]
    assert isinstance(first, dict) and isinstance(second, dict)
    first["image_url"] = ["https://evil.example/x.jpg"]
    second["image_url"] = ["//tile.loc.gov/storage-services/x.jpg"]
    respx_mock.get(SEARCH_URL).respond(200, json=body)
    page = await make_provider().search(search_request(size=5))
    assert page.clips[0].thumbnail_url is None
    assert page.clips[1].thumbnail_url == "https://tile.loc.gov/storage-services/x.jpg"


def test_clip_id_from_url() -> None:
    assert clip_id_from_url("http://www.loc.gov/item/00694211/") == "00694211"
    assert clip_id_from_url("https://www.loc.gov/item/afc2001001.00060/") == "afc2001001.00060"
    assert clip_id_from_url("https://www.loc.gov/item/video-12402") == "video-12402"
    assert clip_id_from_url("https://www.loc.gov/collections/x/") is None
    assert clip_id_from_url("https://evil.example/item/00694211/") is None
    assert clip_id_from_url("https://www.loc.gov/item/../etc/") is None


# --- timeout --------------------------------------------------------------------------------------------------------


def test_timeout_is_ten_seconds() -> None:
    assert LocProvider.info.politeness(Settings()).timeout_s == 10.0
    assert LocProvider.info.politeness(Settings(provider_timeout_s=30)).timeout_s == 10.0


@pytest.mark.respx(assert_all_mocked=True)
async def test_slow_route_times_out_with_ten_second_budget(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(SEARCH_URL).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().search(search_request())
    assert exc.value.code is ErrorCode.UPSTREAM_TIMEOUT
    assert "10 s" in exc.value.model_message()
    assert route.calls
    for call in route.calls:
        assert call.request.extensions["timeout"]["read"] == 10.0


# --- details, rights and renditions ---------------------------------------------------------------------------------


def golden(name: str) -> License:
    data = json.loads((GOLDENS / name).read_text(encoding="utf-8"))
    return License.model_validate_json(json.dumps(data["expected"]))


@pytest.mark.respx(assert_all_mocked=True)
async def test_no_known_restrictions_golden(respx_mock: respx.MockRouter) -> None:
    route_item(respx_mock, PD_FILM, "item_no_known_restrictions.json")
    details = await make_provider().details(PD_FILM)
    lic = details.clip.license
    assert lic == golden("no_known_restrictions.json")
    assert lic.id == NO_KNOWN_RESTRICTIONS
    assert lic.basis is RightsBasis.RIGHTSSTATEMENTS
    assert lic.confidence is Confidence.INFERRED
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required) == (True, True, None)


@pytest.mark.respx(assert_all_mocked=True)
async def test_collection_rights_statement_stays_unknown(respx_mock: respx.MockRouter) -> None:
    # The recorded Paper Print film carries a collection-wide "not aware of restrictions in the vast majority"
    # statement, which is not an item-level determination.
    route_item(respx_mock, PD_FILM, "item_00694211.json")
    details = await make_provider().details(PD_FILM)
    lic = details.clip.license
    assert lic == golden("paper_print_collection_statement.json")
    assert lic.id == UNKNOWN
    assert lic.source_statement is not None
    assert lic.source_statement.startswith("The Library of Congress is not aware")


@pytest.mark.respx(assert_all_mocked=True)
async def test_copyrighted_webcast_golden(respx_mock: respx.MockRouter) -> None:
    route_item(respx_mock, WEBCAST, "item_2021689967.json")
    details = await make_provider().details(WEBCAST)
    lic = details.clip.license
    assert lic == golden("copyrighted_webcast.json")
    assert lic.id == UNKNOWN
    assert lic.commercial_use is None
    assert lic.source_statement is not None
    assert "copyrighted materials" in lic.source_statement


@pytest.mark.respx(assert_all_mocked=True)
async def test_details_renditions_from_files(respx_mock: respx.MockRouter) -> None:
    route_item(respx_mock, PD_FILM, "item_00694211.json")
    details = await make_provider().details(PD_FILM)
    by_id = {r.id: r for r in details.renditions}
    assert set(by_id) == {"00047124.mp4", "00047124.mov"}
    assert by_id["00047124.mp4"].container == "mp4"
    assert by_id["00047124.mp4"].bytes == 60734598
    assert by_id["00047124.mov"].container == "mov"
    assert all(r.url.startswith("https://tile.loc.gov/storage-services/") for r in details.renditions)
    assert details.clip.duration_s == 67
    assert details.clip.title == "Freight train"
    assert details.clip.creator == "White, James H. (James Henry), production"


@pytest.mark.respx(assert_all_mocked=True)
async def test_best_and_smallest(respx_mock: respx.MockRouter) -> None:
    route_item(respx_mock, PD_FILM, "item_00694211.json")
    provider = make_provider()
    best = await provider.resolve_download(PD_FILM, "best")
    smallest = await provider.resolve_download(PD_FILM, "smallest")
    assert best.rendition.id == "00047124.mov"
    assert best.suggested_ext == "mov"
    assert smallest.rendition.id == "00047124.mp4"


@pytest.mark.respx(assert_all_mocked=True)
async def test_download_restricted_has_no_renditions(respx_mock: respx.MockRouter) -> None:
    route_item(respx_mock, WEBCAST, "item_2021689967.json")
    provider = make_provider()
    details = await provider.details(WEBCAST)
    assert details.renditions == ()
    with pytest.raises(OpenFootageError) as exc:
        await provider.resolve_download(WEBCAST, "best")
    assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND
    assert "view-only" in exc.value.model_message()


@pytest.mark.respx(assert_all_mocked=True)
async def test_unknown_rendition_id(respx_mock: respx.MockRouter) -> None:
    route_item(respx_mock, PD_FILM, "item_00694211.json")
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().resolve_download(PD_FILM, "nope.mp4")
    assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND
    assert "view-only" not in exc.value.model_message()


@pytest.mark.respx(assert_all_mocked=True)
async def test_files_on_foreign_hosts_or_not_video_are_ignored(respx_mock: respx.MockRouter) -> None:
    body = fixture("item_00694211.json")
    assert isinstance(body, dict) and isinstance(body["resources"], list)
    resource = body["resources"][0]
    assert isinstance(resource, dict) and isinstance(resource["files"], list)
    resource["files"].append(
        [
            {"mimetype": "video/mp4", "url": "https://evil.example/a.mp4"},
            {"mimetype": "video/mp4", "url": "http://tile.loc.gov/storage-services/b.mp4"},
            {"mimetype": "video/webm", "url": "https://tile.loc.gov/storage-services/c/00047124.mp4", "size": "big"},
            {"mimetype": "audio/mpeg", "url": "https://tile.loc.gov/storage-services/d.mp3"},
            "not a dict",
        ]
    )
    respx_mock.get(ITEM_URL.format(clip_id=PD_FILM)).respond(200, json=body)
    details = await make_provider().details(PD_FILM)
    ids = [r.id for r in details.renditions]
    assert ids == ["00047124.mp4", "00047124.mov", "00047124-2.mp4"]
    assert details.renditions[2].container == "webm"
    assert details.renditions[2].bytes is None


@pytest.mark.respx(assert_all_mocked=True)
async def test_details_not_found(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(ITEM_URL.format(clip_id="00000000")).respond(404, json={"status": 404})
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().details("00000000")
    assert exc.value.code is ErrorCode.CLIP_NOT_FOUND


@pytest.mark.respx(assert_all_mocked=True)
async def test_details_other_status_and_bad_shape(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(ITEM_URL.format(clip_id="00000001")).respond(400)
    respx_mock.get(ITEM_URL.format(clip_id="00000002")).respond(200, json={"resources": []})
    provider = make_provider()
    for clip_id in ("00000001", "00000002"):
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(clip_id)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR


@pytest.mark.respx(assert_all_mocked=True)
async def test_details_error_body_is_not_cached(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(ITEM_URL.format(clip_id=PD_FILM)).respond(503, json=fixture("error_503.json"))
    provider = make_provider()
    with pytest.raises(OpenFootageError):
        await provider.details(PD_FILM)
    route.return_value = httpx.Response(200, json=fixture("item_00694211.json"))
    details = await provider.details(PD_FILM)
    assert details.renditions


@pytest.mark.respx(assert_all_mocked=True)
async def test_missing_or_malformed_thumbnail_is_none(respx_mock: respx.MockRouter) -> None:
    body = fixture("search_edison_train.json")
    assert isinstance(body, dict) and isinstance(body["results"], list)
    first, second = body["results"][0], body["results"][1]
    assert isinstance(first, dict) and isinstance(second, dict)
    first["image_url"] = []
    second["image_url"] = ["https://a\x00b/x.jpg"]
    third = body["results"][2]
    assert isinstance(third, dict)
    third["image_url"] = ["https://xn--/x.jpg"]
    respx_mock.get(SEARCH_URL).respond(200, json=body)
    page = await make_provider().search(search_request(size=5))
    assert page.clips[0].thumbnail_url is None
    assert page.clips[1].thumbnail_url is None
    assert page.clips[2].thumbnail_url is None


@pytest.mark.respx(assert_all_mocked=True)
async def test_non_object_search_body_is_upstream_error(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(200, json=[])
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().search(search_request())
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR


@pytest.mark.respx(assert_all_mocked=True)
async def test_resource_without_file_list_has_no_renditions(respx_mock: respx.MockRouter) -> None:
    body = fixture("item_00694211.json")
    assert isinstance(body, dict) and isinstance(body["resources"], list)
    resource = body["resources"][0]
    assert isinstance(resource, dict)
    resource["files"] = 1  # the shape search results use
    respx_mock.get(ITEM_URL.format(clip_id=PD_FILM)).respond(200, json=body)
    provider = make_provider()
    assert (await provider.details(PD_FILM)).renditions == ()
    with pytest.raises(OpenFootageError) as exc:
        await provider.resolve_download(PD_FILM, "best")
    assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND
    assert "view-only" not in exc.value.model_message()


@pytest.mark.parametrize(
    ("rights", "advisory", "expected"),
    [
        # Collection-wide prose that merely mentions the phrase is not an item-level determination.
        (
            ["<p>Rights vary. Items marked 'No known restrictions on publication' may be used freely; others may not.</p>"],
            None,
            UNKNOWN,
        ),
        (["Some films are in copyright.", "Items listed as no known restrictions on publication are free."], None, UNKNOWN),
        (["<p>No known restrictions on publication.</p>"], None, NO_KNOWN_RESTRICTIONS),
        (["Rights vary; see below."], "No known restrictions on publication.", NO_KNOWN_RESTRICTIONS),
        (["Rights vary."], "Some items have no known restrictions on publication.", UNKNOWN),
    ],
)
@pytest.mark.respx(assert_all_mocked=True)
async def test_no_known_restrictions_only_as_item_statement(
    respx_mock: respx.MockRouter, rights: list[str], advisory: str | None, expected: str
) -> None:
    body = fixture("item_no_known_restrictions.json")
    assert isinstance(body, dict) and isinstance(body["item"], dict)
    body["item"]["rights"] = list[JsonValue](rights)
    body["item"]["rights_advisory"] = advisory
    respx_mock.get(ITEM_URL.format(clip_id=PD_FILM)).respond(200, json=body)
    lic = (await make_provider().details(PD_FILM)).clip.license
    assert lic.id == expected
