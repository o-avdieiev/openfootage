import json
import logging
import time
from pathlib import Path
from typing import Any, Final

import httpx
import pytest
import respx
from pydantic import JsonValue, SecretStr

from openfootage.cache import TTLCache
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, create_client
from openfootage.licenses import PD_MARK, UNKNOWN, AttributionParts
from openfootage.models import Confidence, License, MediaType, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch, validate_clip_id
from openfootage.providers.europeana import (
    COMMONS_DUPLICATE,
    ENV_VAR,
    NO_DIRECT_FILE,
    PAGING_CAP,
    SEARCH_URL,
    EuropeanaProvider,
    clip_id_from_record_id,
    record_id_from_clip_id,
    record_url,
    rights_license,
)
from openfootage.redact import redact_url
from openfootage.registry import Registry
from tests.providers.contract import ProviderContract

FIXTURES: Final = Path(__file__).parent.parent / "fixtures" / "europeana"
GOLDENS: Final = Path(__file__).parent.parent / "fixtures" / "licenses" / "europeana"
TEST_KEY: Final = "test-europeana-key-0123"
OPENBEELDEN: Final = "2051906~data_euscreenXL_https___www_openbeelden_nl_media_80868"
FILMPORTAL: Final = "08626~1037479000000172089"
FOTOTHEK: Final = "188~item_7ED26GS5XHRLG7DZ4HT5G5OHORZHHXSQ"
DIMU: Final = "916121~S_OLM_photo_OLM_91_102_5928"
ALBERTINA: Final = "15508~https___id_kulturpool_at_747edaa0_4f06_4538_af28_93ff6b9f2b9d_cho"
PARTS: Final = AttributionParts(title="t", author=None, source_name="Europeana", page_url="https://www.europeana.eu/item/1/x")


def fixture(name: str) -> JsonValue:
    data: JsonValue = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


def keyed_settings() -> Settings:
    return Settings(europeana_api_key=SecretStr(TEST_KEY))


def route_record(respx_mock: respx.MockRouter, clip_id: str, name: str, status: int = 200) -> respx.Route:
    return respx_mock.get(record_url(clip_id)).respond(status, json=fixture(name))


async def _no_sleep(_seconds: float) -> None:
    return None


def make_provider(settings: Settings | None = None) -> EuropeanaProvider:
    settings = settings or keyed_settings()
    cache: TTLCache[str, bytes] = TTLCache(ttl_s=600, max_bytes=8 * 1024**2, size_of=len)
    return EuropeanaProvider(HttpClient(create_client(settings), cache=cache, sleep=_no_sleep), settings)


def search_request(query: str = "windmill", offset: int = 0, size: int = 10, media_type: MediaType = MediaType.VIDEO) -> ProviderSearch:
    return ProviderSearch(
        query=query, offset=offset, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=media_type
    )


def image_request(query: str = "lighthouse", offset: int = 0, size: int = 10) -> ProviderSearch:
    return search_request(query, offset, size, MediaType.IMAGE)


def golden(name: str) -> License:
    data = json.loads((GOLDENS / name).read_text(encoding="utf-8"))
    return License.model_validate_json(json.dumps(data["expected"]))


class TestEuropeanaContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return EuropeanaProvider(http, settings)

    def settings(self) -> Settings:
        return keyed_settings()

    def search_fixture(self) -> JsonValue:
        return fixture("search_windmill.json")

    def empty_fixture(self) -> JsonValue:
        return fixture("search_empty.json")

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        # A YouTube and a Vimeo record (no direct file), one record without an id, one Openbeelden MP4.
        return fixture("search_unusable.json"), 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_record(respx_mock, OPENBEELDEN, "record_openbeelden_cc_by_sa.json")
        return OPENBEELDEN

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(SEARCH_URL).mock(return_value=response)

    def image_search_fixture(self) -> JsonValue:
        return fixture("search_images_lighthouse.json")

    def image_details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_record(respx_mock, DIMU, "record_image_dimu_pdm.json")
        return DIMU

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        return [
            {
                "query": "apollo",
                "qf": "TYPE:VIDEO",
                "media": "true",
                "reusability": "open",
                "profile": "minimal",
                "start": str(offset + 1),
                "rows": str(size),
            }
        ]

    def error_200_fixture(self) -> JsonValue:
        return fixture("error_200_success_false.json")

    def deep_paging_response(self) -> httpx.Response:
        return httpx.Response(400, json=fixture("error_400_deep_paging.json"))

    def rejected_key_response(self) -> httpx.Response:
        return httpx.Response(401, json=fixture("error_401_key_invalid.json"))


# --- ids -------------------------------------------------------------------------------------------------------------


def test_clip_id_round_trip() -> None:
    record_id = "/2051906/data_euscreenXL_https___www_openbeelden_nl_media_80868"
    assert clip_id_from_record_id(record_id) == OPENBEELDEN
    assert record_id_from_clip_id(OPENBEELDEN) == record_id
    assert validate_clip_id(EuropeanaProvider.info, OPENBEELDEN) == OPENBEELDEN


@pytest.mark.parametrize("record_id", ["", "/", "/only", "no-leading-slash/x", "/a/b/c", "/a b/c", "/a/c?wskey=x"])
def test_clip_id_from_bad_record_id(record_id: str) -> None:
    assert clip_id_from_record_id(record_id) is None


@pytest.mark.parametrize("clip_id", ["a~b~c", "a/b", "~b", "a~", "a~b?x"])
def test_clip_id_pattern_rejects(clip_id: str) -> None:
    with pytest.raises(OpenFootageError):
        validate_clip_id(EuropeanaProvider.info, clip_id)


# --- rights --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("uri", "license_id", "basis", "commercial"),
    [
        ("http://creativecommons.org/publicdomain/mark/1.0/", PD_MARK, RightsBasis.PD_MARK, True),
        ("http://creativecommons.org/publicdomain/zero/1.0/", "CC0-1.0", RightsBasis.CC0, True),
        ("http://creativecommons.org/licenses/by/4.0/", "CC-BY-4.0", RightsBasis.CC_LICENSE, True),
        ("http://creativecommons.org/licenses/by-sa/4.0/", "CC-BY-SA-4.0", RightsBasis.CC_LICENSE, True),
        ("http://creativecommons.org/licenses/by-nc/4.0/", "CC-BY-NC-4.0", RightsBasis.CC_LICENSE, False),
        ("http://creativecommons.org/licenses/by-nd/4.0/", "CC-BY-ND-4.0", RightsBasis.CC_LICENSE, True),
        ("http://creativecommons.org/licenses/by-nc-sa/3.0/nl/", "CC-BY-NC-SA-3.0", RightsBasis.CC_LICENSE, False),
        ("http://rightsstatements.org/vocab/InC/1.0/", UNKNOWN, RightsBasis.UNKNOWN, None),
        ("http://rightsstatements.org/vocab/NoC-US/1.0/", UNKNOWN, RightsBasis.UNKNOWN, None),
        ("http://rightsstatements.org/vocab/NoC-NC/1.0/", UNKNOWN, RightsBasis.UNKNOWN, None),
        ("http://rightsstatements.org/vocab/CNE/1.0/", UNKNOWN, RightsBasis.UNKNOWN, None),
        ("http://www.europeana.eu/rights/rr-f/", UNKNOWN, RightsBasis.UNKNOWN, None),
    ],
)
def test_rights_uri_mapping(uri: str, license_id: str, basis: RightsBasis, commercial: bool | None) -> None:
    lic = rights_license([uri], PARTS)
    assert lic.id == license_id
    assert lic.basis is basis
    assert lic.commercial_use is commercial
    if basis is RightsBasis.UNKNOWN:
        assert lic.source_statement is not None
        assert uri in lic.source_statement
    else:
        assert lic.confidence is Confidence.EXPLICIT_PER_ITEM


def test_rights_nd_forbids_derivatives() -> None:
    lic = rights_license(["http://creativecommons.org/licenses/by-nd/4.0/"], PARTS)
    assert lic.derivatives_allowed is False


def test_no_rights_is_unknown() -> None:
    assert rights_license([], PARTS).id == UNKNOWN


@pytest.mark.parametrize(
    ("uris", "expected"),
    [
        (["http://creativecommons.org/publicdomain/mark/1.0/", "http://creativecommons.org/licenses/by-sa/4.0/"], "CC-BY-SA-4.0"),
        (["http://creativecommons.org/licenses/by/4.0/", "http://creativecommons.org/licenses/by-sa/4.0/"], "CC-BY-SA-4.0"),
        (["http://creativecommons.org/licenses/by-sa/4.0/", "http://creativecommons.org/licenses/by-nc/4.0/"], "CC-BY-NC-4.0"),
        (["http://creativecommons.org/publicdomain/zero/1.0/", "http://creativecommons.org/licenses/by/4.0/"], "CC-BY-4.0"),
        (["http://creativecommons.org/publicdomain/mark/1.0/", "http://rightsstatements.org/vocab/InC/1.0/"], UNKNOWN),
        # Known NC/ND evidence is kept next to an unrecognised URI: commercial_use=false beats unknown.
        (["http://creativecommons.org/licenses/by-nc/4.0/", "http://rightsstatements.org/vocab/InC/1.0/"], "CC-BY-NC-4.0"),
        (["http://creativecommons.org/licenses/by-nd/4.0/", "http://www.europeana.eu/rights/unknown/"], "CC-BY-ND-4.0"),
    ],
)
def test_more_restrictive_rights_win(uris: list[str], expected: str) -> None:
    for order in (uris, list(reversed(uris))):
        lic = rights_license(order, PARTS)
        assert lic.id == expected
        assert lic.source_statement is not None
        assert "differ" in lic.source_statement


def test_restrictive_rights_next_to_unknown_never_become_commercial() -> None:
    lic = rights_license(["http://rightsstatements.org/vocab/InC/1.0/", "http://creativecommons.org/licenses/by-nc-sa/4.0/"], PARTS)
    assert lic.commercial_use is False
    assert lic.share_alike is True


def test_duplicate_rights_are_not_a_mismatch() -> None:
    uri = "http://creativecommons.org/licenses/by-sa/4.0/"
    lic = rights_license([uri, uri], PARTS)
    assert lic.id == "CC-BY-SA-4.0"
    assert lic.source_statement is None


# --- search ----------------------------------------------------------------------------------------------------------


@pytest.mark.respx(assert_all_mocked=True)
async def test_search_maps_openbeelden_and_filmportal(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(200, json=fixture("search_windmill.json"))
    page = await make_provider().search(search_request(size=5))  # the fixture keeps 5 of 13 results
    assert page.total == 13
    assert not page.exhausted
    first = page.clips[0]
    assert first.clip_id == OPENBEELDEN
    assert first.unusable_reason is None
    assert first.title == "The windmill sails in Warneveld are turning again"
    assert first.page_url == "https://www.europeana.eu/item/2051906/data_euscreenXL_https___www_openbeelden_nl_media_80868"
    assert first.creator == "Netherlands Institute for Sound & Vision"
    assert first.thumbnail_url is not None
    assert first.thumbnail_url.startswith("https://api.europeana.eu/thumbnail/v2/")
    assert first.license.id == "CC-BY-SA-4.0"
    assert "Polygoon-Profilti" in first.license.attribution_text
    assert all(clip.unusable_reason is None for clip in page.clips)
    film = next(clip for clip in page.clips if clip.clip_id == FILMPORTAL)
    assert film.date == "1915"
    assert film.license.id == PD_MARK
    for clip in page.clips:
        assert "utm_" not in clip.page_url
        assert "REDACTED" not in clip.model_dump_json()


@pytest.mark.respx(assert_all_mocked=True)
async def test_search_marks_records_without_direct_file(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(200, json=fixture("search_unusable.json"))
    page = await make_provider().search(search_request())
    reasons = [clip.unusable_reason for clip in page.clips]
    assert reasons[0] == reasons[1] == "no direct media file on an allowed host"
    assert reasons[2] == "unusable record"
    assert reasons[3] is None
    assert page.exhausted  # 4 of 4 results


@pytest.mark.parametrize(
    ("url", "usable"),
    [
        ("https://www.openbeelden.nl/files/80/80884.mp4", True),
        ("http://www.openbeelden.nl/files/80/80884.ogv", True),  # upgraded to https for an allowlisted host
        ("https://www.filmportal.de/sites/default/files/video/x.mp4", True),
        ("https://www.openbeelden.nl/media/80868", False),  # a landing page, not a file
        ("http://evil.example/www.openbeelden.nl/x.mp4", False),
        ("https://openbeelden.nl.evil.example/x.mp4", False),
        ("https://youtu.be/abc", False),
        ("ftp://www.openbeelden.nl/x.mp4", False),
    ],
)
async def test_direct_media_hosts(url: str, usable: bool, respx_mock: respx.MockRouter) -> None:
    body = fixture("search_windmill.json")
    assert isinstance(body, dict)
    items = body["items"]
    assert isinstance(items, list)
    record = items[0]
    assert isinstance(record, dict)
    body = {**body, "items": [{**record, "edmIsShownBy": [url]}], "totalResults": 1}
    respx_mock.get(SEARCH_URL).respond(200, json=body)
    page = await make_provider().search(search_request())
    assert (page.clips[0].unusable_reason is None) is usable


async def test_search_sends_key_and_never_logs_it(respx_mock: respx.MockRouter, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    route = respx_mock.get(SEARCH_URL).respond(200, json=fixture("search_windmill.json"))
    await make_provider().search(search_request())
    request = route.calls.last.request
    assert request.url.params["wskey"] == TEST_KEY
    assert TEST_KEY not in redact_url(str(request.url))
    assert TEST_KEY not in caplog.text


async def test_echoed_key_never_reaches_clips(respx_mock: respx.MockRouter) -> None:
    """Europeana echoes the key in ``apikey`` and in ``guid``/``link``; none of it may leak into results."""
    text = json.dumps(fixture("search_windmill.json")).replace("REDACTED", TEST_KEY)
    body = json.loads(text)
    for item in body["items"]:
        item["guid"] = item["id"] and f"https://www.europeana.eu/item{item['id']}?utm_campaign={TEST_KEY}"
        item["link"] = f"https://api.europeana.eu/record{item['id']}.json?wskey={TEST_KEY}"
    respx_mock.get(SEARCH_URL).respond(200, json=body)
    page = await make_provider().search(search_request())
    assert TEST_KEY not in page.model_dump_json()


async def test_paging_stops_at_cap(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(SEARCH_URL).respond(200, json=fixture("search_windmill.json"))
    page = await make_provider().search(search_request(offset=PAGING_CAP - 5, size=50))
    params = route.calls.last.request.url.params
    assert (params["start"], params["rows"]) == ("996", "5")
    assert page.native_count == 5
    page = await make_provider().search(search_request(offset=PAGING_CAP, size=10))
    assert page.exhausted
    assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]
    assert route.call_count == 1


async def test_upstream_deep_paging_error_is_a_warning(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(400, json=fixture("error_400_deep_paging.json"))
    page = await make_provider().search(search_request(offset=500))
    assert page.exhausted
    assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]


async def test_other_400_is_an_error(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(400, json={"success": False, "error": "Invalid query", "code": "400-QS"})
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().search(search_request())
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR


async def test_empty_query_searches_everything(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(SEARCH_URL).respond(200, json=fixture("search_empty.json"))
    await make_provider().search(search_request(query="   "))
    assert route.calls.last.request.url.params["query"] == "*"


async def test_search_unexpected_shape(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(200, json={"success": True, "items": "nope"})
    with pytest.raises(OpenFootageError):
        await make_provider().search(search_request())


# --- details ---------------------------------------------------------------------------------------------------------


async def test_details_openbeelden(respx_mock: respx.MockRouter) -> None:
    route = route_record(respx_mock, OPENBEELDEN, "record_openbeelden_cc_by_sa.json")
    details = await make_provider().details(OPENBEELDEN)
    assert route.calls.last.request.url.params["wskey"] == TEST_KEY
    clip = details.clip
    assert clip.clip_id == OPENBEELDEN
    assert clip.title == "The windmill sails in Warneveld are turning again"
    assert clip.creator == "Netherlands Institute for Sound & Vision"
    assert clip.duration_s == pytest.approx(53.36)
    assert (clip.width, clip.height) == (352, 288)
    assert clip.date == "1956-04-14"
    assert clip.thumbnail_url is not None
    assert clip.thumbnail_url.startswith("https://api.europeana.eu/thumbnail/v2/")
    assert [(r.id, r.container, r.width, r.height) for r in details.renditions] == [("288p", "mp4", 352, 288)]
    assert details.renditions[0].url == "https://www.openbeelden.nl/files/80/80884.80867.WEEKNUMMER561-HRE0000D706.mp4"
    assert clip.license == golden("cc_by_sa_4.json")


async def test_details_filmportal_pdm(respx_mock: respx.MockRouter) -> None:
    route_record(respx_mock, FILMPORTAL, "record_filmportal_pdm.json")
    details = await make_provider().details(FILMPORTAL)
    assert details.clip.license == golden("pdm_filmportal.json")
    assert details.clip.date == "1915"
    rendition = details.renditions[0]
    assert (rendition.id, rendition.bytes, rendition.height) == ("480p", 73_411_576, 480)
    target = await make_provider().resolve_download(FILMPORTAL, "best")
    assert target.url == rendition.url
    assert target.suggested_ext == "mp4"


async def test_details_rights_mismatch_restrictive_wins(respx_mock: respx.MockRouter) -> None:
    route_record(respx_mock, FILMPORTAL, "record_rights_mismatch.json")
    lic = (await make_provider().details(FILMPORTAL)).clip.license
    assert lic == golden("rights_mismatch.json")
    assert lic.id == "CC-BY-NC-ND-4.0"
    assert lic.commercial_use is False


async def test_details_not_found(respx_mock: respx.MockRouter) -> None:
    route_record(respx_mock, OPENBEELDEN, "error_404_record.json", status=404)
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().details(OPENBEELDEN)
    assert exc.value.code is ErrorCode.CLIP_NOT_FOUND


async def test_details_rejected_key(respx_mock: respx.MockRouter) -> None:
    route_record(respx_mock, OPENBEELDEN, "error_401_key_invalid.json", status=401)
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().details(OPENBEELDEN)
    assert exc.value.code is ErrorCode.API_KEY_REJECTED


async def test_details_unexpected_shape(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(record_url(OPENBEELDEN)).respond(200, json={"success": True, "object": {"aggregations": "x"}})
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().details(OPENBEELDEN)
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR


async def test_details_without_direct_file(respx_mock: respx.MockRouter) -> None:
    body = fixture("record_openbeelden_cc_by_sa.json")
    text = json.dumps(body).replace("https://www.openbeelden.nl/files/", "https://youtu.be/files/")
    respx_mock.get(record_url(OPENBEELDEN)).respond(200, json=json.loads(text))
    details = await make_provider().details(OPENBEELDEN)
    assert details.renditions == ()
    assert details.clip.unusable_reason == "no direct media file on an allowed host"
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().resolve_download(OPENBEELDEN, "best")
    assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND


async def test_details_minimal_record_falls_back(respx_mock: respx.MockRouter) -> None:
    record = {
        "success": True,
        "object": {
            "about": "/08626/1037479000000172089",
            "type": "VIDEO",
            "aggregations": [
                {
                    "edmRights": {"def": ["http://creativecommons.org/publicdomain/zero/1.0/"]},
                    "edmIsShownBy": "http://www.openbeelden.nl/files/x.webm",
                }
            ],
            "proxies": [{"europeanaProxy": False, "dcTitle": {"de": ["Ein Film"]}}],
        },
    }
    respx_mock.get(record_url(FILMPORTAL)).respond(200, json=record)
    details = await make_provider().details(FILMPORTAL)
    assert details.clip.title == "Ein Film"
    assert details.clip.creator == "Europeana"
    assert details.clip.license.id == "CC0-1.0"
    assert [(r.id, r.container, r.url) for r in details.renditions] == [("original", "webm", "https://www.openbeelden.nl/files/x.webm")]


# --- registry and keys -----------------------------------------------------------------------------------------------


def _registry(settings: Settings) -> Registry:
    return Registry.load(HttpClient(create_client(settings)), settings, builtins=BUILTIN_PROVIDERS, entry_points=lambda: ())


def test_registered_and_disabled_without_key(monkeypatch: pytest.MonkeyPatch) -> None:
    assert EuropeanaProvider in BUILTIN_PROVIDERS
    monkeypatch.delenv(ENV_VAR, raising=False)
    row = next(r for r in _registry(Settings(europeana_api_key=None)).sources().sources if r.id == "europeana")
    assert row.enabled is False
    assert row.disabled_reason == f"missing API key: set {ENV_VAR}"
    row = next(r for r in _registry(keyed_settings()).sources().sources if r.id == "europeana")
    assert row.enabled is True


def test_no_demo_key_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    source = (Path(__file__).parent.parent.parent / "src" / "openfootage" / "providers" / "europeana.py").read_text(encoding="utf-8")
    assert "api2demo" not in source
    assert Settings(europeana_api_key=None).api_key(ENV_VAR) is None


async def test_search_edge_records(respx_mock: respx.MockRouter) -> None:
    items = [
        {"id": "/1/a", "type": "IMAGE", "title": ["  ", "Picture"], "rights": ["http://creativecommons.org/publicdomain/zero/1.0/"]},
        {"id": "/1/b", "title": ["No media"], "edmIsShownBy": ["https:///x.mp4"]},
        {"id": "/1/c", "title": ["No media"], "edmIsShownBy": []},
    ]
    respx_mock.get(SEARCH_URL).respond(200, json={"success": True, "totalResults": 3, "items": items})
    page = await make_provider().search(search_request())
    assert page.clips[0].title == "Picture"
    assert page.clips[0].unusable_reason == "not a video (IMAGE)"
    assert [c.unusable_reason for c in page.clips[1:]] == [NO_DIRECT_FILE, NO_DIRECT_FILE]
    assert page.clips[2].license.id == UNKNOWN


async def test_details_server_error_raises(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(record_url(OPENBEELDEN)).respond(410, json={"success": False})
    with pytest.raises(OpenFootageError) as exc:
        await make_provider().details(OPENBEELDEN)
    assert exc.value.code is ErrorCode.UPSTREAM_ERROR


async def test_details_renditions_with_equal_heights_get_unique_ids(respx_mock: respx.MockRouter) -> None:
    resources = [
        {"about": f"https://www.openbeelden.nl/files/{n}.mp4", "ebucoreHasMimeType": "video/mp4", "ebucoreHeight": 288} for n in range(3)
    ]
    record = {
        "success": True,
        "object": {
            "about": "/1/a",
            "aggregations": [{"edmRights": {"def": ["http://creativecommons.org/licenses/by/4.0/"]}, "webResources": resources}],
        },
    }
    respx_mock.get(record_url(OPENBEELDEN)).respond(200, json=record)
    details = await make_provider().details(OPENBEELDEN)
    assert [r.id for r in details.renditions] == ["288p", "288p-2", "288p-3"]
    assert details.clip.title == OPENBEELDEN


# --- images ----------------------------------------------------------------------------------------------------------


def test_supports_video_and_image() -> None:
    assert EuropeanaProvider.info.media_types == frozenset({MediaType.VIDEO, MediaType.IMAGE})


async def test_image_search_sends_image_type(respx_mock: respx.MockRouter) -> None:
    route = respx_mock.get(SEARCH_URL).respond(200, json=fixture("search_images_lighthouse.json"))
    await make_provider().search(image_request(offset=20, size=8))
    params = route.calls.last.request.url.params
    assert params["qf"] == "TYPE:IMAGE"
    assert params["reusability"] == "open"
    assert params["media"] == "true"
    assert params["start"] == "21"
    assert params["rows"] == "8"


async def test_image_search_maps_hosts_and_commons_duplicates(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(200, json=fixture("search_images_lighthouse.json"))
    page = await make_provider().search(image_request(size=8))
    assert page.total == 2570
    assert not page.exhausted
    assert page.native_count == len(page.clips) == 8
    by_id = {clip.clip_id: clip for clip in page.clips}
    reasons = [clip.unusable_reason for clip in page.clips]
    # Commons duplicate, register.muinas.ee (http only), Fotothek (http upgraded), www.muis.ee (403), iip-thumb.smk.dk,
    # two DigitaltMuseum images, one Albertina image.
    assert reasons == [COMMONS_DUPLICATE, NO_DIRECT_FILE, None, NO_DIRECT_FILE, NO_DIRECT_FILE, None, None, None]
    for clip in page.clips:
        assert clip.media_type is MediaType.IMAGE
        assert clip.duration_s is None
    fotothek = by_id[FOTOTHEK]
    assert fotothek.license.id == "CC-BY-SA-4.0"
    assert fotothek.license.confidence is Confidence.EXPLICIT_PER_ITEM
    assert fotothek.creator == "Deutsche Fotothek"
    assert by_id[DIMU].license.id == PD_MARK
    assert by_id[ALBERTINA].license.id == PD_MARK  # an extensionless dispatcher URL on an allowlisted host


@pytest.mark.parametrize(
    ("url", "usable"),
    [
        ("http://fotothek.slub-dresden.de/fotos/df_ld_0023155.jpg", True),
        ("https://collections.smvk.se/carlotta-vkm/web/image/zoom/1905191/image.jpg", True),
        ("https://lh3.googleusercontent.com/abc", False),  # any Google user can host files there
        ("https://s3.eu-central-1.wasabisys.com/someone-else/x.jpg", False),
        ("https://s3.eu-central-1.wasabisys.com/nlicached/x.jpg", False),  # only as a redirect target
        ("https://media.jhn.ngo/proxy?url=https://media.jhn.ngo/NLI/x/full/max/0/default.jpg", True),
        ("https://upload.wikimedia.org/wikipedia/commons/b/b5/x.jpg", True),
        ("https://mm.dimu.org/image/022wYWioPYAc?dimension=1200x1200", True),
        ("https://www.muis.ee/digitaalhoidla/api/meedia/originaal?id=1", False),
        ("https://evil.googleusercontent.com/abc", False),
        ("https://mm.dimu.org/files/x.mp4", False),  # a video file in the image lane
        ("https://mm.dimu.org/files/x.pdf", False),
    ],
)
async def test_image_media_hosts(url: str, usable: bool, respx_mock: respx.MockRouter) -> None:
    body = fixture("search_images_lighthouse.json")
    assert isinstance(body, dict)
    items = body["items"]
    assert isinstance(items, list)
    record = items[2]
    assert isinstance(record, dict)
    body = {**body, "items": [{**record, "edmIsShownBy": [url]}], "totalResults": 1}
    respx_mock.get(SEARCH_URL).respond(200, json=body)
    page = await make_provider().search(image_request())
    assert (page.clips[0].unusable_reason is None) is usable


async def test_image_lane_marks_other_types(respx_mock: respx.MockRouter) -> None:
    items = [{"id": "/1/a", "type": "VIDEO", "title": ["Film"], "edmIsShownBy": ["https://www.openbeelden.nl/files/1.mp4"]}]
    respx_mock.get(SEARCH_URL).respond(200, json={"success": True, "totalResults": 1, "items": items})
    page = await make_provider().search(image_request())
    assert page.clips[0].unusable_reason == "not an image (VIDEO)"


async def test_image_details_dimu(respx_mock: respx.MockRouter) -> None:
    route_record(respx_mock, DIMU, "record_image_dimu_pdm.json")
    details = await make_provider().details(DIMU)
    clip = details.clip
    assert clip.media_type is MediaType.IMAGE
    assert clip.duration_s is None
    assert clip.unusable_reason is None
    assert clip.title == "Fyr."  # the provider's own proxy comes before Europeana's translation
    assert clip.creator == "Örebro County Museum"
    assert clip.license.id == PD_MARK
    assert (clip.width, clip.height) == (540, 550)
    assert [r.id for r in details.renditions] == ["w540", "w540-2"]
    assert {r.container for r in details.renditions} == {"jpg"}
    assert all(r.url.startswith("https://mm.dimu.org/image/") for r in details.renditions)
    target = await make_provider().resolve_download(DIMU, "best")
    assert target.suggested_ext == "jpg"


async def test_image_details_fotothek_upgrades_http(respx_mock: respx.MockRouter) -> None:
    route_record(respx_mock, FOTOTHEK, "record_image_fotothek_by_sa.json")
    details = await make_provider().details(FOTOTHEK)
    assert details.clip.media_type is MediaType.IMAGE
    assert details.clip.license.id == "CC-BY-SA-4.0"
    (rendition,) = details.renditions  # the landing page and the IIIF manifest are not files
    assert rendition.url == "https://fotothek.slub-dresden.de/fotos/df_ld_0023155.jpg"
    assert (rendition.width, rendition.height, rendition.bytes) == (1600, 1598, 786950)


async def test_image_details_albertina_without_extension(respx_mock: respx.MockRouter) -> None:
    route_record(respx_mock, ALBERTINA, "record_image_albertina_pdm.json")
    details = await make_provider().details(ALBERTINA)
    (rendition,) = details.renditions
    assert rendition.container == "jpg"
    assert rendition.url == "https://sammlungenonline.albertina.at/internal/media/dispatcher/474908"
    assert (details.clip.width, details.clip.height) == (3634, 4398)


@pytest.mark.parametrize(
    ("mime", "about", "container"),
    [
        ("image/png", "https://mm.dimu.org/a", "png"),
        ("image/tiff", "https://mm.dimu.org/a", "tif"),
        ("image/webp", "https://mm.dimu.org/a", "webp"),
        (None, "https://mm.dimu.org/a.jpeg", "jpeg"),
        (None, "https://mm.dimu.org/a", None),  # no type and no extension: not provably a file
        ("image/jp2", "https://mm.dimu.org/a.jp2", None),  # browsers cannot render JPEG 2000
        ("video/mp4", "https://mm.dimu.org/a.mp4", None),  # never a video rendition on an image record
        ("text/html", "https://mm.dimu.org/a.jpg", None),
    ],
)
async def test_image_rendition_containers(mime: str | None, about: str, container: str | None, respx_mock: respx.MockRouter) -> None:
    resource: dict[str, JsonValue] = {"about": about}
    if mime:
        resource["ebucoreHasMimeType"] = mime
    record = {
        "success": True,
        "object": {
            "about": "/916121/x",
            "type": "IMAGE",
            "aggregations": [{"edmRights": {"def": ["http://creativecommons.org/publicdomain/zero/1.0/"]}, "webResources": [resource]}],
        },
    }
    respx_mock.get(record_url(DIMU)).respond(200, json=record)
    details = await make_provider().details(DIMU)
    assert details.clip.media_type is MediaType.IMAGE
    assert [r.container for r in details.renditions] == ([container] if container else [])
    assert (details.clip.unusable_reason is None) is (container is not None)


async def test_image_details_commons_duplicate(respx_mock: respx.MockRouter) -> None:
    record: Any = fixture("record_image_dimu_pdm.json")
    for org in record["object"]["organizations"]:
        org["prefLabel"] = {"en": ["Wikimedia Commons Community"]}
    respx_mock.get(record_url(DIMU)).respond(200, json=record)
    details = await make_provider().details(DIMU)
    assert details.clip.unusable_reason == COMMONS_DUPLICATE


async def test_image_details_nc_rights_stay_non_commercial(respx_mock: respx.MockRouter) -> None:
    text = json.dumps(fixture("record_image_fotothek_by_sa.json")).replace("licenses/by-sa/4.0/", "licenses/by-nc-sa/4.0/")
    respx_mock.get(record_url(FOTOTHEK)).respond(200, json=json.loads(text))
    lic = (await make_provider().details(FOTOTHEK)).clip.license
    assert lic.id == "CC-BY-NC-SA-4.0"
    assert lic.commercial_use is False


async def test_image_details_noc_us_is_unknown(respx_mock: respx.MockRouter) -> None:
    text = json.dumps(fixture("record_image_fotothek_by_sa.json")).replace(
        "http://creativecommons.org/licenses/by-sa/4.0/", "http://rightsstatements.org/vocab/NoC-US/1.0/"
    )
    respx_mock.get(record_url(FOTOTHEK)).respond(200, json=json.loads(text))
    lic = (await make_provider().details(FOTOTHEK)).clip.license
    assert lic.id == UNKNOWN
    assert lic.commercial_use is None


async def test_image_details_license_golden(respx_mock: respx.MockRouter) -> None:
    route_record(respx_mock, FOTOTHEK, "record_image_fotothek_by_sa.json")
    details = await make_provider().details(FOTOTHEK)
    assert details.clip.license == golden("image_cc_by_sa_4_fotothek.json")


async def test_image_search_empty(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(SEARCH_URL).respond(200, json=fixture("search_images_empty.json"))
    page = await make_provider().search(image_request(query="zzqxjvbnotaword"))
    assert page.clips == ()
    assert page.exhausted


@pytest.mark.parametrize(
    ("location", "allowed"),
    [
        ("https://s3.eu-central-1.wasabisys.com/nlicached/FL1.jpg", True),
        ("https://s3.eu-central-1.wasabisys.com/someone-else/FL1.jpg", False),
        ("https://s3.eu-central-1.wasabisys.com/nlicached-evil/FL1.jpg", False),
        ("https://s3.eu-central-1.wasabisys.com/nlicached/../evil/FL1.jpg", False),
        ("https://s3.eu-central-1.wasabisys.com/nlicached/%2e%2e/evil/FL1.jpg", False),
        ("https://s3.eu-central-1.wasabisys.com/nlicached/%252e%252e/evil/FL1.jpg", False),
        ("https://evil.s3.eu-central-1.wasabisys.com/nlicached/FL1.jpg", False),
        ("https://s3.eu-central-1.wasabisys.com:8443/nlicached/FL1.jpg", False),
        ("https://user@s3.eu-central-1.wasabisys.com/nlicached/FL1.jpg", False),
        ("http://s3.eu-central-1.wasabisys.com/nlicached/FL1.jpg", False),
        ("https://lh3.googleusercontent.com/abc", False),
    ],
)
async def test_redirects_to_shared_storage_are_limited_to_the_library_bucket(
    location: str, allowed: bool, respx_mock: respx.MockRouter
) -> None:
    start = "https://media.jhn.ngo/proxy?url=x"
    respx_mock.get(start).respond(302, headers={"Location": location})
    target = respx_mock.route(host__regex="wasabisys|googleusercontent").respond(200, content=b"x")
    info = EuropeanaProvider.info
    async with create_client(Settings()) as client:
        stream = HttpClient(client).stream_download(
            info.id,
            info.politeness(Settings()),
            start,
            allowed_suffixes=info.download_host_suffixes,
            redirect_prefixes=info.download_redirect_prefixes,
        )
        if allowed:
            async with stream as response:
                assert response.status_code == 200
        else:
            with pytest.raises(OpenFootageError) as exc:
                async with stream:
                    pass
            assert exc.value.code is ErrorCode.HOST_NOT_ALLOWED
    assert target.called is allowed
