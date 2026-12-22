import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import JsonValue

from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient
from openfootage.licenses import PD_MARK, UNKNOWN
from openfootage.models import Confidence, License, MediaType, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS, wellcome
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.providers.wellcome import WellcomeProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "wellcome"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "wellcome"
API = "https://api.wellcomecollection.org/catalogue/v2/images"
SEARCH_RE = r"^https://api\.wellcomecollection\.org/catalogue/v2/images\?"
IIIF = "https://iiif.wellcomecollection.org/image/L0011861"
PDM_ID = "avd5pgjb"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def search_request(offset: int = 0, size: int = 10, *, commercial_only: bool = False) -> ProviderSearch:
    return ProviderSearch(
        query="hogarth",
        offset=offset,
        size=size,
        filters=MetadataFilters(),
        deadline=time.monotonic() + 60,
        media_type=MediaType.IMAGE,
        commercial_only=commercial_only,
    )


def route_image(respx_mock: respx.MockRouter, clip_id: str = PDM_ID, body: JsonValue | httpx.Response = None) -> respx.Route:
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load(f"image_{clip_id}.json"))
    return respx_mock.get(url__startswith=f"{API}/{clip_id}").mock(return_value=response)


def route_info(respx_mock: respx.MockRouter, base: str = IIIF, body: JsonValue | httpx.Response = None) -> respx.Route:
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load("info_L0011861.json"))
    return respx_mock.get(f"{base}/info.json").mock(return_value=response)


class TestWellcomeContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return WellcomeProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_page.json")
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_page.json")
        body["results"] = [*body["results"][:2], "odd", {"id": "../x", "source": {"id": "abcdefgh"}}]
        return body, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_image(respx_mock)
        route_info(respx_mock)
        return PDM_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__regex=SEARCH_RE).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        page, start = divmod(offset, size)
        pages = [page + 1] if start == 0 else [page + 1, page + 2]
        return [{"query": "apollo", "page": str(p), "pageSize": str(size), "include": "source.contributors"} for p in pages]

    def error_200_fixture(self) -> JsonValue | None:
        return {"errorType": "http", "httpStatus": 500, "label": "Internal Server Error", "type": "Error"}

    def deep_paging_response(self) -> httpx.Response | None:
        return httpx.Response(400, json=load("error_deep_paging.json"))

    # --- provider specific ---------------------------------------------------------------------------------------

    def test_registered(self) -> None:
        assert WellcomeProvider in BUILTIN_PROVIDERS

    def test_image_only(self) -> None:
        assert WellcomeProvider.info.media_types == frozenset({MediaType.IMAGE})

    async def test_search_maps_fixture(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        page = await provider.search(search_request())
        assert "locations.license" not in route.calls.last.request.url.params
        assert page.total == 320
        assert not page.exhausted
        first, second = page.clips[:2]
        assert first.clip_id == "xpwzv5ha"
        assert first.license.id == PD_MARK
        assert first.page_url.startswith("https://wellcomecollection.org/works/")
        assert first.page_url.endswith("/images?id=xpwzv5ha")
        assert first.thumbnail_url is not None
        assert first.thumbnail_url.startswith("https://iiif.wellcomecollection.org/image/")
        assert first.thumbnail_url.endswith("/full/400,/0/default.jpg")
        assert (first.width, first.height, first.duration_s) == (None, None, None)
        assert second.license.id == "CC-BY-4.0"
        assert second.license.attribution_required is True
        hogarth = next(c for c in page.clips if c.clip_id == "ngqdmtbx")
        assert hogarth.creator == "William Hogarth"

    async def test_commercial_only_filters_upstream(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        await provider.search(search_request(commercial_only=True))
        assert route.calls.last.request.url.params["locations.license"] == wellcome.COMMERCIAL_LICENSES

    async def test_last_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        body["totalResults"] = 10
        assert (await self.search_with(provider, respx_mock, body)).exhausted

    async def test_window_past_cap_skips_the_second_page(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        body["totalResults"] = 50_000
        route = self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(offset=9991, size=9))
        assert route.call_count == 1
        assert page.exhausted
        assert any(w.code is ErrorCode.DEEP_PAGING_LIMIT for w in page.warnings)

    async def test_upstream_cap_answer_is_deep_paging(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(400, json=load("error_deep_paging.json")))
        page = await provider.search(search_request(offset=9900, size=100))
        assert page.exhausted
        assert any(w.code is ErrorCode.DEEP_PAGING_LIMIT for w in page.warnings)

    async def test_other_400_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(400, json=load("error_page_size.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_records_without_usable_images(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        template = body["results"][0]
        location = template["locations"][0]
        presentation = {
            **location,
            "locationType": {"id": "iiif-presentation"},
            "url": "https://iiif.wellcomecollection.org/presentation/v2/x",
        }
        body["results"] = [
            {**template, "id": "aaaaaaa1", "locations": [presentation]},
            {**template, "id": "aaaaaaa2", "locations": [{**location, "url": "https://evil.example/image/x/info.json"}]},
            {**template, "id": "aaaaaaa3", "locations": [{**location, "accessConditions": [{"status": {"id": "restricted"}}]}]},
            {**template, "id": "aaaaaaa4", "locations": [{**location, "accessConditions": []}]},
            {**template, "id": "aaaaaaa5", "source": {"id": "../x", "title": "t"}},
            {
                **template,
                "id": "aaaaaaa6",
                "locations": ["odd", location],
                "source": {"id": "abcdefgh", "title": " ", "contributors": ["odd", {"agent": {"label": " "}}]},
            },
        ]
        page = await self.search_with(provider, respx_mock, body)
        reasons = [c.unusable_reason for c in page.clips]
        assert reasons == [
            "no IIIF image",
            "no IIIF image",
            "access not open (restricted)",
            "access not open (unknown)",
            "unusable record",
            "access not open (unknown)",  # an unreadable location proves nothing
        ]
        assert page.clips[5].title == "Wellcome image aaaaaaa6"
        assert page.clips[5].creator == "Wellcome Collection"

    # --- details -------------------------------------------------------------------------------------------------

    async def test_details_renditions_from_info_json(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        image = route_image(respx_mock)
        route_info(respx_mock)
        details = await provider.details(PDM_ID)
        assert image.calls.last.request.url.params["include"] == "source.contributors"
        assert (details.clip.width, details.clip.height) == (1182, 1674)
        assert [(r.id, r.width, r.height) for r in details.renditions] == [("max", 1182, 1674), ("w843", 843, 1194)]
        assert details.renditions[0].url == f"{IIIF}/full/max/0/default.jpg"
        assert (await provider.resolve_download(PDM_ID, "best")).rendition.id == "max"
        assert (await provider.resolve_download(PDM_ID, "w843")).url == f"{IIIF}/full/843,/0/default.jpg"

    async def test_details_large_image_and_unparseable_info(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image(respx_mock)
        route_info(respx_mock, body={"@id": IIIF, "width": 4000, "height": 3000})
        assert [r.id for r in (await provider.details(PDM_ID)).renditions] == ["max", "w843", "w1920"]

    async def test_details_info_without_sizes(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image(respx_mock)
        route_info(respx_mock, body={"@id": IIIF, "width": "wide"})
        details = await provider.details(PDM_ID)
        assert [(r.id, r.width) for r in details.renditions] == [("max", None)]

    async def test_details_in_copyright_image_is_unknown(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image(respx_mock, "hwjyh7rg")
        route_info(respx_mock, "https://iiif.wellcomecollection.org/image/b28684722_0002.jp2", {"@id": "x", "width": 900, "height": 600})
        details = await provider.details("hwjyh7rg")
        assert details.clip.license.id == UNKNOWN
        assert details.clip.creator == "Duncan, Flockhart & Co."

    async def test_details_restricted_image_has_no_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load(f"image_{PDM_ID}.json")
        body["locations"][0]["accessConditions"] = [{"status": {"id": "closed"}}]
        route_image(respx_mock, body=body)
        route_info(respx_mock)
        details = await provider.details(PDM_ID)
        assert details.clip.unusable_reason == "access not open (closed)"
        assert details.renditions == ()

    async def test_details_without_iiif_image(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load(f"image_{PDM_ID}.json")
        body["locations"] = []
        route_image(respx_mock, body=body)
        details = await provider.details(PDM_ID)
        assert details.renditions == ()
        assert details.clip.license.id == UNKNOWN

    async def test_details_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image(respx_mock, body=httpx.Response(404, json=load("error_not_found.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(PDM_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_other_status_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image(respx_mock, body=httpx.Response(400, text="bad"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(PDM_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_bad_shape(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image(respx_mock, body={"type": "Image", "id": 5})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(PDM_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_other_id_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image(respx_mock, body={**load(f"image_{PDM_ID}.json"), "id": "bbbbbbbb"})
        route_info(respx_mock)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(PDM_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND


# --- license goldens -------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {
        "pdm",
        "cc_by",
        "cc_by_nc",
        "in_copyright",
        "pdm_two_locations",
        "conflicting_locations",
        "cc_by_url_mismatch",
        "cc0",
    }


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = WellcomeProvider.__new__(WellcomeProvider)
    clip = provider._clip(wellcome._Image.model_validate(case["input"]))
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_golden_flags() -> None:
    def golden(name: str) -> License:
        return License.model_validate_json(json.dumps(json.loads((GOLDENS / f"{name}.json").read_text(encoding="utf-8"))["expected"]))

    pdm = golden("pdm")
    assert (pdm.basis, pdm.confidence, pdm.commercial_use) == (RightsBasis.PD_MARK, Confidence.EXPLICIT_PER_ITEM, True)
    assert golden("cc_by_nc").commercial_use is False
    for name in ("in_copyright", "conflicting_locations", "cc_by_url_mismatch"):
        assert golden(name).id == UNKNOWN


@pytest.mark.parametrize("bad", ["odd", {"license": "in-copyright"}, {"license": {"id": ["inc"]}}])
def test_unreadable_location_makes_the_licence_unknown(bad: JsonValue) -> None:
    provider = WellcomeProvider.__new__(WellcomeProvider)
    case = json.loads(sorted(GOLDENS.glob("*by*.json"))[0].read_text(encoding="utf-8"))["input"]
    before = provider._clip(wellcome._Image.model_validate(case))
    assert before is not None
    case["locations"].append(bad)
    after = provider._clip(wellcome._Image.model_validate(case))
    assert after is not None
    assert after.license.id == UNKNOWN
    assert after.license.commercial_use is None
