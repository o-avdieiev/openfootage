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
from openfootage.http import HttpClient, create_client
from openfootage.licenses import UNKNOWN
from openfootage.models import Confidence, License, MediaType, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS, aic
from openfootage.providers.aic import AicProvider
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.registry import Registry
from openfootage.service import FootageService
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "aic"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "aic"
SEARCH_URL = "https://api.artic.edu/api/v1/artworks/search"
ARTWORK_URL = "https://api.artic.edu/api/v1/artworks/"
PD_ID = "51719"
PD_IMAGE = "e8e67721-bbb1-d007-82bd-c430ea73db70"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def search_request(offset: int = 0, size: int = 10) -> ProviderSearch:
    return ProviderSearch(
        query="cats", offset=offset, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
    )


def route_artwork(respx_mock: respx.MockRouter, clip_id: str = PD_ID, body: JsonValue | httpx.Response = None) -> respx.Route:
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load(f"artwork_{clip_id}.json"))
    return respx_mock.get(url__startswith=ARTWORK_URL + clip_id).mock(return_value=response)


class TestAicContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return AicProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_page.json")
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_page.json")
        body["data"] = body["data"][:3]
        body["data"].append({"id": "../x"})
        return body, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_artwork(respx_mock)
        return PD_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__startswith=SEARCH_URL).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        page, start = divmod(offset, size)
        pages = [page + 1] if start == 0 else [page + 1, page + 2]
        return [{"q": "apollo", "page": str(p), "limit": str(size), "query[term][is_public_domain]": "true"} for p in pages]

    def error_200_fixture(self) -> JsonValue | None:
        return {"status": 500, "error": "Internal error", "detail": "search backend unavailable"}

    def deep_paging_response(self) -> httpx.Response | None:
        return httpx.Response(403, json=load("error_deep_paging.json"))

    # --- provider specific ---------------------------------------------------------------------------------------

    def test_registered(self) -> None:
        assert AicProvider in BUILTIN_PROVIDERS

    def test_image_only(self) -> None:
        assert AicProvider.info.media_types == frozenset({MediaType.IMAGE})

    async def test_search_sends_aic_user_agent_and_pd_filter(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        await provider.search(search_request())
        request = route.calls.last.request
        assert request.headers["AIC-User-Agent"].startswith("openfootage/")
        assert request.headers["AIC-User-Agent"] == request.headers["User-Agent"]
        params = request.url.params
        assert params["query[term][is_public_domain]"] == "true"
        assert params["fields"] == aic.FIELDS

    async def test_search_maps_fixture(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        assert page.total == 62347
        assert not page.exhausted
        first, second, no_image = page.clips[:3]
        assert first.clip_id == "119335"
        assert first.creator == "Spanish or south German"
        assert (first.width, first.height) == (2911, 2250)
        assert first.thumbnail_url == "https://www.artic.edu/iiif/2/fe394433-14ae-89e0-136f-31cbdb390771/full/843,/0/default.jpg"
        assert first.page_url == "https://www.artic.edu/artworks/119335"
        assert first.license.id == "CC0-1.0"
        assert second.creator == "Théophile-Alexandre Pierre Steinlen"
        assert second.date == "1909"
        assert no_image.unusable_reason == "no image"
        assert no_image.thumbnail_url is None

    async def test_last_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        body["pagination"]["total"] = 10
        page = await self.search_with(provider, respx_mock, body)
        assert page.exhausted

    async def test_window_past_cap_skips_the_second_page(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        page = await provider.search(search_request(offset=991, size=9))
        assert route.call_count == 1  # page 112 of 9 would pass the 1,000-record cap
        assert route.calls.last.request.url.params["page"] == "111"
        assert page.exhausted
        assert any(w.code is ErrorCode.DEEP_PAGING_LIMIT for w in page.warnings)

    async def test_upstream_cap_answer_is_deep_paging(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(403, json=load("error_deep_paging.json")))
        page = await provider.search(search_request(offset=900, size=100))
        assert page.exhausted
        assert any(w.code is ErrorCode.DEEP_PAGING_LIMIT for w in page.warnings)

    async def test_other_403_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(403, json={"status": 403, "error": "Forbidden"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_bad_records_are_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        body["data"] = [{"id": 0, "title": "x"}, "odd", {**body["data"][0], "image_id": "../../etc"}, {"id": 5, "title": "  "}]
        page = await self.search_with(provider, respx_mock, body)
        assert [c.unusable_reason for c in page.clips] == ["unusable record", "unusable record", "no image", "no image"]
        assert page.clips[3].title == "Artwork 5"

    # --- details -------------------------------------------------------------------------------------------------

    async def test_details_public_domain_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_artwork(respx_mock)
        details = await provider.details(PD_ID)
        assert route.calls.last.request.url.params["fields"] == aic.FIELDS
        assert details.clip.media_type is MediaType.IMAGE
        assert details.clip.license.id == "CC0-1.0"
        assert [(r.id, r.width, r.height) for r in details.renditions] == [
            ("w843", 843, 648),
            ("w1200", 1200, 922),
            ("w1686", 1686, 1296),
        ]
        assert details.renditions[2].url == f"https://www.artic.edu/iiif/2/{PD_IMAGE}/full/1686,/0/default.jpg"
        assert (await provider.resolve_download(PD_ID, "best")).rendition.id == "w1686"
        smallest = await provider.resolve_download(PD_ID, "smallest")
        assert (smallest.rendition.id, smallest.suggested_ext) == ("w843", "jpg")

    async def test_download_sends_the_aic_header(self, respx_mock: respx.MockRouter, tmp_path: Path) -> None:
        """AIC's image server answers 403 to a download without ``AIC-User-Agent``."""

        def image(request: httpx.Request) -> httpx.Response:
            if "AIC-User-Agent" not in request.headers:
                return httpx.Response(403)
            return httpx.Response(200, content=b"\xff\xd8\xff\xe0" + b"\0" * 100, headers={"Content-Type": "image/jpeg"})

        clip_id = self.details_fixture(respx_mock)
        respx_mock.get(url__startswith="https://www.artic.edu/iiif/2/").mock(side_effect=image)
        settings = Settings()
        async with create_client(settings) as client:
            http = HttpClient(client)
            service = FootageService(Registry.load(http, settings, builtins=(AicProvider,), entry_points=lambda: ()), http, settings)
            result = await service.download("aic", clip_id, "smallest", download_dir=tmp_path)
        assert Path(result.path).suffix == ".jpg"
        assert "AIC-User-Agent" not in Path(result.sidecar_path).read_text(encoding="utf-8")

    async def test_details_copyrighted_work_is_unknown_and_843_only(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_artwork(respx_mock, "28067")
        details = await provider.details("28067")
        lic = details.clip.license
        assert lic.id == UNKNOWN
        assert lic.commercial_use is None
        assert lic.source_statement is not None
        assert "Picasso" in lic.source_statement
        assert [r.id for r in details.renditions] == ["w843"]

    async def test_details_small_image(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("artwork_51719.json")
        body["data"]["thumbnail"] = {"width": 600, "height": 400}
        route_artwork(respx_mock, body=body)
        assert [(r.id, r.width, r.height) for r in (await provider.details(PD_ID)).renditions] == [("w600", 600, 400)]

    async def test_details_without_sizes_offers_843(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("artwork_51719.json")
        body["data"]["thumbnail"] = None
        route_artwork(respx_mock, body=body)
        assert [(r.id, r.height) for r in (await provider.details(PD_ID)).renditions] == [("w843", None)]

    async def test_details_without_image_has_no_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("artwork_51719.json")
        body["data"]["image_id"] = None
        route_artwork(respx_mock, body=body)
        details = await provider.details(PD_ID)
        assert details.renditions == ()
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download(PD_ID, "best")
        assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND

    async def test_details_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_artwork(respx_mock, body=httpx.Response(404, json=load("error_not_found.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(PD_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_other_status_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_artwork(respx_mock, body=httpx.Response(400, text="bad"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(PD_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_bad_shape(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_artwork(respx_mock, body={"data": {"id": "x"}})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(PD_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_other_id_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("artwork_51719.json")
        body["data"]["id"] = 1
        route_artwork(respx_mock, body=body)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(PD_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND


# --- license goldens -------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"pd_cc0", "copyright_notice", "pd_flag_with_notice", "not_public_domain"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = AicProvider.__new__(AicProvider)
    clip = provider._clip(aic._Artwork.model_validate(case["input"]))
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_cc0_golden_flags() -> None:
    case = json.loads((GOLDENS / "pd_cc0.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert (lic.basis, lic.confidence, lic.commercial_use, lic.attribution_required) == (
        RightsBasis.CC0,
        Confidence.EXPLICIT_PER_ITEM,
        True,
        False,
    )
