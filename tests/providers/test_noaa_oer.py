import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import JsonValue

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient
from openfootage.models import Caveat, Confidence, License, RightsBasis
from openfootage.providers import noaa_oer
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.providers.noaa_oer import NoaaOerProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "noaa_oer"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "noaa_oer"
SEARCH_URL = "https://data.noaa.gov/onestop/api/search/search/granule"
DETAILS_PREFIX = "https://data.noaa.gov/onestop/api/search/granule/"
OCTOPUS_ID = "10d898aa-c8f6-11e5-8a0e-5cf3fce58b90"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def body_of(request: httpx.Request) -> Any:  # noqa: ANN401 - parsed JSON request body
    return json.loads(request.content)


def search_request(query: str = "octopus", offset: int = 0, size: int = 10) -> ProviderSearch:
    return ProviderSearch(query=query, offset=offset, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60)


def route_details(respx_mock: respx.MockRouter, response: httpx.Response | None = None) -> respx.Route:
    return respx_mock.get(url__startswith=DETAILS_PREFIX).mock(
        return_value=response or httpx.Response(200, json=load("details_octopus.json"))
    )


class TestNoaaOerContract(ProviderContract):
    search_method = "POST"

    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return NoaaOerProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_octopus.json")
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_octopus.json")
        body["data"] = body["data"][:3]
        body["data"].append({"id": "../etc/passwd", "type": "granule", "attributes": {"title": "x"}})
        return body, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_details(respx_mock)
        return OCTOPUS_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.post(SEARCH_URL).mock(return_value=response)

    def native_params(self, request: httpx.Request) -> dict[str, str]:
        body = body_of(request)
        return {"q": body["queries"][0]["value"], "offset": str(body["page"]["offset"]), "max": str(body["page"]["max"])}

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        return [{"q": "apollo", "offset": str(offset), "max": str(size)}]

    def error_200_fixture(self) -> JsonValue:
        # Synthetic: OneStop serves its "errors" body with 4xx/5xx statuses, but one with HTTP 200 must not be cached.
        result: JsonValue = load("deep_paging_500.json")
        return result

    def deep_paging_response(self) -> httpx.Response:
        return httpx.Response(500, json=load("deep_paging_500.json"))

    # --- search ------------------------------------------------------------------------------------------------

    async def test_search_request_body(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request("deep-sea coral: (vents)*", offset=20, size=7))
        request = route.calls.last.request
        assert request.headers["Content-Type"] == "application/json"
        assert body_of(request) == {
            "queries": [{"type": "queryText", "value": r"deep\-sea coral\: \(vents\)\*"}],
            "filters": [{"type": "facet", "name": "projects", "values": ["NOAAOceanExploration"]}],
            "facets": False,
            "page": {"max": 7, "offset": 20},
            "summary": False,
        }

    async def test_search_maps_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        page = await provider.search(search_request(size=5))
        assert page.native_count == 5
        assert page.total == 889
        assert page.exhausted is False
        clip = next(c for c in page.clips if c.clip_id == OCTOPUS_ID)
        assert clip.title.startswith("Video segment from DIVE15 of ROV Shakedown for Deep Discoverer")
        assert clip.duration_s == 227.0
        assert clip.height == 360
        assert clip.width is None
        assert clip.date == "2013-06-05"
        assert clip.creator == "NOAA Ocean Exploration"
        assert clip.page_url == "https://data.noaa.gov/onestop/granules/details/" + OCTOPUS_ID
        assert (
            clip.thumbnail_url
            == "https://data.nodc.noaa.gov/oer/video/EX1302/Imagery/EX1302_DIVE15_20130605/EX1302_IMG_20130605T134508Z_ROVHD_OCTOPUS.jpg"
        )
        assert clip.description is not None
        assert clip.description.startswith("EX1302_VID_20130605T134322Z_ROVHD_OCTOPUS.mov recorded by the HD camera")
        assert clip.unusable_reason is None
        lic = clip.license
        assert (lic.id, lic.basis, lic.confidence) == (licenses.US_GOV_PD, RightsBasis.US_GOV_WORK, Confidence.SOURCE_DEFAULT)
        assert lic.caveats == {Caveat.NO_ENDORSEMENT}
        assert "courtesy NOAA Ocean Exploration" in lic.attribution_text

    async def test_highlight_record_without_thumbnail(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        clip = page.clips[0]
        assert clip.title.startswith("Highlight Video from DIVE01")
        assert clip.duration_s == 54.0
        assert clip.thumbnail_url is None
        assert clip.unusable_reason is None

    async def test_http_thumbnail_is_dropped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, load("search_http_thumbnail.json"))
        assert page.clips[0].thumbnail_url is None
        assert page.clips[0].unusable_reason is None

    async def test_last_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_octopus.json")
        body["meta"]["total"] = 7
        route = self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(offset=2, size=5))
        assert route.called
        assert page.exhausted
        assert page.total == 7

    async def test_short_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_octopus.json")
        del body["meta"]
        page = await self.search_with(provider, respx_mock, body)
        assert page.total is None
        assert page.exhausted

    async def test_page_size_is_capped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(size=500))
        assert body_of(route.calls.last.request)["page"]["max"] == 100

    async def test_window_never_crosses_the_cap(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        # Verified live: offset + max past 10,000 answers HTTP 500, so the window is clamped before the request.
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(offset=9_995, size=50))
        assert body_of(route.calls.last.request)["page"] == {"max": 5, "offset": 9_995}

    async def test_beyond_cap_is_not_requested(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(500, json=load("deep_paging_500.json")))
        page = await provider.search(search_request(offset=10_000))
        assert not route.called
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_invalid_request_400_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(400, json=load("invalid_request_400.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_bad_ids_shapes_and_missing_mp4_are_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_octopus.json")
        data = body["data"]
        data[0]["id"] = "EX1302_DIVE15"  # not a UUID
        data[1] = {"id": data[1]["id"]}  # no attributes
        data[2]["attributes"]["links"] = [link for link in data[2]["attributes"]["links"] if link.get("linkProtocol") != "HTTP"]
        for link in data[3]["attributes"]["links"]:
            link["linkUrl"] = "https://evil.example/x_Low.mp4"
        page = await self.search_with(provider, respx_mock, body)
        assert page.native_count == len(page.clips) == 5
        assert [c.unusable_reason for c in page.clips[:2]] == ["unusable record", "unusable record"]
        assert page.clips[2].unusable_reason == noaa_oer.NO_MP4_REASON
        assert page.clips[2].height is None
        assert page.clips[3].unusable_reason == noaa_oer.NO_MP4_REASON
        assert page.clips[4].unusable_reason is None

    async def test_body_without_data_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        with pytest.raises(OpenFootageError) as exc:
            await self.search_with(provider, respx_mock, {"meta": {"total": 0}})
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_missing_title_falls_back_to_file_identifier(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_octopus.json")
        attributes = body["data"][1]["attributes"]
        del attributes["title"], attributes["beginDate"]
        page = await self.search_with(provider, respx_mock, body)
        assert page.clips[1].title == "EX1302_DIVE15_20130605T134322Z_ROVHD_OCTOPUS"
        assert page.clips[1].duration_s is None
        assert page.clips[1].date is None

    # --- licence -----------------------------------------------------------------------------------------------

    async def test_partner_collection_is_downgraded(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_octopus.json")
        body["data"][1]["attributes"]["parentIdentifier"] = "gov.noaa.nodc:0123456"
        page = await self.search_with(provider, respx_mock, body)
        lic = page.clips[1].license
        assert lic.id == licenses.GOV_HOSTED
        assert lic.basis is RightsBasis.AGENCY_POLICY
        assert Caveat.THIRD_PARTY_CONTENT in lic.caveats
        assert lic.commercial_use is None
        assert lic.confidence is Confidence.INFERRED
        assert "public domain" not in lic.attribution_text

    async def test_courtesy_credit_is_downgraded(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_octopus.json")
        body["data"][1]["attributes"]["description"] += " Video courtesy of Ocean Exploration Trust."
        page = await self.search_with(provider, respx_mock, body)
        lic = page.clips[1].license
        assert lic.id == licenses.GOV_HOSTED
        assert Caveat.THIRD_PARTY_CONTENT in lic.caveats
        assert "courtesy Ocean Exploration Trust, via NOAA Ocean Exploration" in lic.attribution_text

    async def test_noaa_courtesy_credit_stays_public_domain(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_octopus.json")
        body["data"][1]["attributes"]["description"] += " Video courtesy of NOAA Ocean Exploration, Gulf of Mexico 2014."
        page = await self.search_with(provider, respx_mock, body)
        assert page.clips[1].license.id == licenses.US_GOV_PD

    @pytest.mark.parametrize(
        "credit",
        [
            "NOAA Ocean Exploration and Ocean Exploration Trust",
            "NOAA/Schmidt Ocean Institute",
            "NOAA Ocean Exploration, Woods Hole Oceanographic Institution",
            "Ocean Exploration Trust via NOAA Ocean Exploration",
        ],
    )
    async def test_shared_noaa_credit_is_downgraded(self, provider: Provider, respx_mock: respx.MockRouter, credit: str) -> None:
        body = load("search_octopus.json")
        body["data"][1]["attributes"]["description"] += f" Video courtesy of {credit}."
        page = await self.search_with(provider, respx_mock, body)
        lic = page.clips[1].license
        assert lic.id == licenses.GOV_HOSTED
        assert lic.commercial_use is None
        assert Caveat.THIRD_PARTY_CONTENT in lic.caveats

    @pytest.mark.parametrize(
        "credit",
        ["NOAA Office of Ocean Exploration and Research", "NOAA/OER", "NOAA Okeanos Explorer Program, Mid-Cayman Rise 2011"],
    )
    async def test_federal_only_credit_stays_public_domain(self, provider: Provider, respx_mock: respx.MockRouter, credit: str) -> None:
        body = load("search_octopus.json")
        body["data"][1]["attributes"]["description"] += f" Video courtesy of {credit}."
        page = await self.search_with(provider, respx_mock, body)
        assert page.clips[1].license.id == licenses.US_GOV_PD

    @pytest.mark.parametrize("field", ["title", "description"])
    async def test_copyright_notice_is_unknown(self, provider: Provider, respx_mock: respx.MockRouter, field: str) -> None:
        body = load("search_octopus.json")
        body["data"][1]["attributes"][field] += " Copyright 2014 Example Films."
        body["data"][1]["attributes"]["parentIdentifier"] = "gov.noaa.nodc:0123456"
        page = await self.search_with(provider, respx_mock, body)
        lic = page.clips[1].license
        assert lic.id == licenses.UNKNOWN
        assert lic.basis is RightsBasis.UNKNOWN
        assert lic.commercial_use is None
        assert Caveat.THIRD_PARTY_CONTENT in lic.caveats

    # --- details -----------------------------------------------------------------------------------------------

    async def test_details_maps_the_360p_rendition(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_details(respx_mock)
        details = await provider.details(OCTOPUS_ID)
        assert str(route.calls.last.request.url) == DETAILS_PREFIX + OCTOPUS_ID
        assert details.clip.clip_id == OCTOPUS_ID
        assert details.clip.duration_s == 227.0
        [rendition] = details.renditions
        assert (rendition.id, rendition.container, rendition.height, rendition.width) == ("360p", "mp4", 360, None)
        assert rendition.url == (
            "https://data.nodc.noaa.gov/oer/video/EX1302/Video/EX1302_DIVE15_20130605/Compressed/"
            "EX1302_VID_20130605T134322Z_ROVHD_OCTOPUS_Low.mp4"
        )
        for wanted in ("best", "smallest", "360p"):
            target = await provider.resolve_download(OCTOPUS_ID, wanted)
            assert target.rendition == rendition
            assert target.suggested_ext == "mp4"

    async def test_details_uppercase_id_is_normalised(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_details(respx_mock)
        details = await provider.details(OCTOPUS_ID.upper())
        assert str(route.calls.last.request.url) == DETAILS_PREFIX + OCTOPUS_ID
        assert details.clip.clip_id == OCTOPUS_ID

    async def test_details_without_mp4_has_no_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("details_octopus.json")
        body["data"][0]["attributes"]["links"] = [{"linkProtocol": "HTTP", "linkUrl": "https://data.nodc.noaa.gov/oer/x.mov"}]
        route_details(respx_mock, httpx.Response(200, json=body))
        details = await provider.details(OCTOPUS_ID)
        assert details.renditions == ()
        assert details.clip.unusable_reason == noaa_oer.NO_MP4_REASON
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download(OCTOPUS_ID, "best")
        assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND

    @pytest.mark.parametrize(
        "body",
        [
            {"data": []},
            {"data": [{"id": "00000000-0000-0000-0000-000000000000", "type": "granule", "attributes": {"title": "other"}}]},
        ],
    )
    async def test_details_not_found(self, provider: Provider, respx_mock: respx.MockRouter, body: JsonValue) -> None:
        route_details(respx_mock, httpx.Response(200, json=body))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(OCTOPUS_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_outside_ocean_exploration_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("details_octopus.json")
        body["data"][0]["attributes"]["gcmdProjects"] = ["Some Other Project"]
        route_details(respx_mock, httpx.Response(200, json=body))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(OCTOPUS_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_404_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_details(respx_mock, httpx.Response(404, json={"errors": []}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(OCTOPUS_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_500_stays_an_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        # Verified live: an unknown id answers HTTP 500, indistinguishable from an outage, so it is not "not found".
        route_details(respx_mock, httpx.Response(500, json=load("not_found_500.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(OCTOPUS_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR


# --- helpers -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Video segment ... recorded at 2013-06-05T13:43:22Z for 227 seconds", 227.0),
        ("Highlight Video from DIVE01 (EX1705) for 1 second", 1.0),
        ("No duration here", None),
        (None, None),
    ],
)
def test_duration_from_title(title: str | None, expected: float | None) -> None:
    assert noaa_oer.duration_from_title(title) == expected


@pytest.mark.parametrize(
    ("formats", "expected"),
    [
        (["QUICKTIME WRAPPED/.MOV, CODEC=APPLE PRORES 422, 1080I, 145MBPS", "MP4 WRAPPED/.MP4, CODEC=H.264, 360P, 1.5MBPS"], 360),
        (["MP4 WRAPPED/.MP4, CODEC=H.264, 720p, 3MBPS"], 720),
        (["MP4 WRAPPED/.MP4, CODEC=H.264"], None),
        (["QUICKTIME WRAPPED/.MOV, CODEC=APPLE PRORES 422, 1080I, 145MBPS"], None),
        ([], None),
    ],
)
def test_mp4_height(formats: list[str], expected: int | None) -> None:
    assert noaa_oer.mp4_height(formats) == expected


def test_escape_query() -> None:
    assert noaa_oer.escape_query('a+b && c || !d (e) {f} [g] ^h "i" ~j *k ?l :m \\n /o') == (
        r"a\+b \&\& c \|\| \!d \(e\) \{f\} \[g\] \^h \"i\" \~j \*k \?l \:m \\n \/o"
    )


# --- license goldens ---------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"oer_plain", "partner_collection"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = NoaaOerProvider.__new__(NoaaOerProvider)
    record = noaa_oer._Granule.model_validate(case["input"])
    clip = provider._clip(record)
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))
