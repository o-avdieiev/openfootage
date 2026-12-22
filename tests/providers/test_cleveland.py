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
from openfootage.licenses import UNKNOWN
from openfootage.models import Confidence, License, MediaType, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS, cleveland
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.providers.cleveland import ClevelandProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "cleveland"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "cleveland"
API = "https://openaccess-api.clevelandart.org/api/artworks/"
SEARCH_RE = r"^https://openaccess-api\.clevelandart\.org/api/artworks/\?"
CC0_ID = "441847"
CDN = "https://openaccess-cdn.clevelandart.org/2021.130/2021.130_"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def search_request(offset: int = 0, size: int = 10) -> ProviderSearch:
    return ProviderSearch(
        query="cats", offset=offset, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
    )


def route_artwork(respx_mock: respx.MockRouter, clip_id: str = CC0_ID, body: JsonValue | httpx.Response = None) -> respx.Route:
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load(f"artwork_{clip_id}.json"))
    return respx_mock.get(url__startswith=API + clip_id).mock(return_value=response)


class TestClevelandContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return ClevelandProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_page.json")
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_page.json")
        body["data"] = [*body["data"][:2], "odd", {"id": -1}]
        return body, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_artwork(respx_mock)
        return CC0_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__regex=SEARCH_RE).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        return [{"q": "apollo", "skip": str(offset), "limit": str(size), "cc0": "1", "has_image": "1"}]

    def error_200_fixture(self) -> JsonValue | None:
        # Synthetic: the API's error bodies carry "detail" and no "data".
        return {"detail": "Internal Server Error"}

    # --- provider specific ---------------------------------------------------------------------------------------

    def test_registered(self) -> None:
        assert ClevelandProvider in BUILTIN_PROVIDERS

    def test_image_only(self) -> None:
        assert ClevelandProvider.info.media_types == frozenset({MediaType.IMAGE})

    async def test_search_maps_fixture(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        page = await provider.search(search_request())
        assert route.calls.last.request.url.params["fields"] == cleveland.FIELDS
        assert page.total == 68
        assert not page.exhausted
        first = page.clips[0]
        assert (first.clip_id, first.title) == ("441847", "Square Bowl with Pampas Cats")
        assert (first.width, first.height) == (3400, 2273)
        assert first.thumbnail_url == CDN + "web.jpg"
        assert first.page_url == "https://clevelandart.org/art/2021.130"
        assert first.license.id == "CC0-1.0"
        assert first.creator is None
        assert page.clips[2].creator == "Théophile Alexandre Steinlen"

    async def test_last_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        assert (await provider.search(search_request(offset=58))).exhausted

    async def test_records_without_usable_images(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        template = body["data"][0]
        body["data"] = [
            {**template, "id": 1, "images": {}},
            {**template, "id": 2, "images": None},
            {**template, "id": 3, "images": {"web": {"url": "https://evil.example/x.jpg", "filename": "x.jpg"}}},
            {**template, "id": 4, "images": {"web": "odd", "print": {"url": "https://openaccess-cdn.clevelandart.org/a/b.pdf"}}},
            {**template, "id": 5, "images": {"web": {"url": "https://openaccess-cdn.clevelandart.org/a/b"}}},
            {**template, "id": 6, "url": "https://evil.example/art/x", "title": " ", "creators": ["odd", {"name": " "}]},
        ]
        page = await self.search_with(provider, respx_mock, body)
        assert [c.unusable_reason for c in page.clips] == ["no image"] * 5 + [None]
        last = page.clips[5]
        assert (last.page_url, last.title, last.creator) == ("https://clevelandart.org/art/6", "Artwork 6", None)

    # --- details -------------------------------------------------------------------------------------------------

    async def test_details_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_artwork(respx_mock)
        details = await provider.details(CC0_ID)
        assert route.calls.last.request.url.params["fields"] == cleveland.FIELDS
        assert [(r.id, r.container, r.width, r.height, r.bytes) for r in details.renditions] == [
            ("web", "jpg", 900, 602, 178755),
            ("print", "jpg", 3400, 2273, 1324348),
            ("full", "tif", 6350, 4246, 80911028),
        ]
        assert (await provider.resolve_download(CC0_ID, "best")).rendition.id == "print"
        assert (await provider.resolve_download(CC0_ID, "smallest")).rendition.id == "web"
        full = await provider.resolve_download(CC0_ID, "full")
        assert (full.url, full.suggested_ext) == (CDN + "full.tif", "tif")

    async def test_details_copyrighted_work(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_artwork(respx_mock, "166815")
        details = await provider.details("166815")
        assert details.clip.license.id == UNKNOWN
        assert details.clip.unusable_reason == "no image"
        assert details.renditions == ()

    async def test_details_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_artwork(respx_mock, body=httpx.Response(404, json=load("error_not_found.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(CC0_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_other_status_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_artwork(respx_mock, body=httpx.Response(400, text="bad"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(CC0_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_bad_shape(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_artwork(respx_mock, body={"data": {"id": "x"}})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(CC0_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_other_id_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load(f"artwork_{CC0_ID}.json")
        body["data"]["id"] = 1
        route_artwork(respx_mock, body=body)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(CC0_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND


# --- license goldens -------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"cc0", "copyrighted", "cc0_with_copyright"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = ClevelandProvider.__new__(ClevelandProvider)
    clip = provider._clip(cleveland._Artwork.model_validate(case["input"]))
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_cc0_golden_flags() -> None:
    case = json.loads((GOLDENS / "cc0.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert (lic.basis, lic.confidence, lic.commercial_use) == (RightsBasis.CC0, Confidence.EXPLICIT_PER_ITEM, True)
