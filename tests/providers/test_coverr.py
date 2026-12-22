import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from pydantic import JsonValue, SecretStr

from openfootage import licenses
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, create_client
from openfootage.models import Caveat, Confidence, License, MediaType, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS, coverr
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.providers.coverr import CoverrProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "coverr"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "coverr"
TEST_KEY = "test-key-not-real-coverr"
SEARCH_RE = r"^https://api\.coverr\.co/videos\?"
VIDEO_URL = "https://api.coverr.co/videos/"
VIDEO_ID = "S1YbPl1NfI"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def search_request(offset: int = 0, size: int = 10) -> ProviderSearch:
    return ProviderSearch(query="forest", offset=offset, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60)


def route_video(respx_mock: respx.MockRouter, body: JsonValue | httpx.Response = None) -> respx.Route:
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load(f"video_{VIDEO_ID}.json"))
    return respx_mock.get(url__startswith=VIDEO_URL + VIDEO_ID).mock(return_value=response)


class TestCoverrContract(ProviderContract):
    def settings(self) -> Settings:
        return Settings(coverr_api_key=SecretStr(TEST_KEY))

    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return CoverrProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        """A full page of 10: the three fixture hits cycled with distinct ids (so paging tests see a non-short page)."""
        body = load("search_page.json")
        hits = body["hits"]
        body["hits"] = [{**hits[i % 3], "id": f"{hits[i % 3]['id']}{i}"} for i in range(10)]
        body["page_size"] = 10
        result: JsonValue = body
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_page.json")
        body["hits"] += ["odd", {"id": "../x"}]
        return body, 5

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_video(respx_mock)
        return VIDEO_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__regex=SEARCH_RE).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        page, start = divmod(offset, size)
        pages = [page] if start == 0 else [page, page + 1]  # zero-based
        return [{"query": "apollo", "page": str(p), "page_size": str(size), "filter": "is_premium:false"} for p in pages]

    def error_200_fixture(self) -> JsonValue | None:
        return {"error": "Internal error"}

    # --- provider specific ---------------------------------------------------------------------------------------

    def test_registered(self) -> None:
        assert CoverrProvider in BUILTIN_PROVIDERS

    def test_video_only_and_keyed(self) -> None:
        assert CoverrProvider.info.media_types == frozenset({MediaType.VIDEO})
        assert CoverrProvider.info.requires_key == "OPENFOOTAGE_COVERR_API_KEY"

    async def test_search_sends_key_header_and_maps_hits(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_page.json")))
        page = await provider.search(search_request(size=3))
        request = route.calls.last.request
        assert request.headers["x-api-key"] == TEST_KEY
        assert TEST_KEY not in str(request.url)
        assert page.total == 36
        assert not page.exhausted
        plain, ai, premium = page.clips
        assert (plain.clip_id, plain.duration_s, plain.width, plain.height) == (VIDEO_ID, 11.625, 2048, 1152)
        assert plain.thumbnail_url == "https://storage.coverr.co/t/QatsCWWAorI71sZ33DkHZREGWruZCHsg"
        assert plain.page_url == "https://coverr.co/videos/S1YbPl1NfI"
        assert plain.date == "2024-03-15"
        assert plain.license.id == licenses.COVERR_LICENSE
        assert plain.license.attribution_text.endswith(
            "video by Coverr (https://coverr.co) (Coverr License). Source: https://coverr.co/videos/S1YbPl1NfI"
        )
        assert Caveat.AI_GENERATED in ai.license.caveats
        assert ai.license.commercial_use is True
        assert premium.license.id == licenses.UNKNOWN
        assert premium.license.commercial_use is None

    async def test_last_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        body["pages"] = 1
        self.route_search(respx_mock, httpx.Response(200, json=body))
        assert (await provider.search(search_request(size=3))).exhausted

    async def test_slug_and_missing_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        first = body["hits"][0]
        first.update(slug="cutting-wood-s1ybpl1nfi", title=" ", thumbnail="http://storage.coverr.co/t/x", duration=0, published_at=None)
        body["hits"][1]["slug"] = "../evil"
        page = await self.search_with(provider, respx_mock, body)
        clip = page.clips[0]
        assert clip.page_url == "https://coverr.co/videos/cutting-wood-s1ybpl1nfi"
        assert clip.title == "Coverr video S1YbPl1NfI"
        assert clip.thumbnail_url == "https://storage.coverr.co/p/QatsCWWAorI71sZ33DkHZREGWruZCHsg"
        assert (clip.duration_s, clip.date) == (None, None)
        assert page.clips[1].page_url == "https://coverr.co/videos/Xr7Ab2Cd9Q"

    @pytest.mark.parametrize("status", [401, 403])
    async def test_rejected_key_statuses(self, provider: Provider, respx_mock: respx.MockRouter, status: int) -> None:
        self.route_search(respx_mock, httpx.Response(status, json=load("error_401.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    def test_repr_hides_key(self, provider: Provider) -> None:
        assert repr(provider) == "CoverrProvider()"

    # --- details -------------------------------------------------------------------------------------------------

    async def test_details_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_video(respx_mock)
        details = await provider.details(VIDEO_ID)
        assert route.calls.last.request.headers["x-api-key"] == TEST_KEY
        assert [(r.id, r.width, r.height) for r in details.renditions] == [("mp4", 2048, 1152), ("preview", None, None)]
        assert "/download?" in details.renditions[0].url
        assert (await provider.resolve_download(VIDEO_ID, "best")).rendition.id == "mp4"
        target = await provider.resolve_download(VIDEO_ID, "preview")
        assert (target.suggested_ext, target.url.startswith("https://storage.coverr.co/")) == ("mp4", True)

    async def test_details_falls_back_to_mp4_and_skips_foreign_hosts(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load(f"video_{VIDEO_ID}.json")
        body["urls"]["mp4_download"] = "https://evil.example/x.mp4"
        body["urls"]["mp4_preview"] = None
        route_video(respx_mock, body)
        details = await provider.details(VIDEO_ID)
        assert [r.url for r in details.renditions] == [body["urls"]["mp4"]]

    async def test_details_without_urls(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load(f"video_{VIDEO_ID}.json")
        del body["urls"]
        route_video(respx_mock, body)
        assert (await provider.details(VIDEO_ID)).renditions == ()

    @pytest.mark.parametrize("flag", ["is_premium", "is_sponsored", "sponsor"])
    async def test_premium_or_sponsored_details_offer_nothing(self, provider: Provider, respx_mock: respx.MockRouter, flag: str) -> None:
        body = load(f"video_{VIDEO_ID}.json")
        body[flag] = True if flag != "sponsor" else "Shutterstock"
        route_video(respx_mock, body)
        details = await provider.details(VIDEO_ID)
        assert details.clip.license.id == licenses.UNKNOWN
        assert details.renditions == ()

    async def test_source_without_free_flags_is_explained(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_page.json")
        assert (await self.search_with(provider, respx_mock, body)).warnings == ()
        for record in body["hits"]:
            record.pop("is_premium", None)
        fresh = self.make_provider(HttpClient(create_client(self.settings())), self.settings())
        (warning,) = (await self.search_with(fresh, respx_mock, body)).warnings
        assert (warning.code, warning.source) == (ErrorCode.LICENSE_FLAG_MISSING, "coverr")
        assert "free" in warning.message

    @pytest.mark.parametrize("value", ["absent", None, 0, "", "false"])
    async def test_without_an_explicit_free_flag_nothing_is_usable(
        self, provider: Provider, respx_mock: respx.MockRouter, value: object
    ) -> None:
        video, page = load(f"video_{VIDEO_ID}.json"), load("search_page.json")
        for record in (video, page["hits"][0]):
            record.pop("is_premium")
            if value != "absent":
                record["is_premium"] = value
        route_video(respx_mock, video)
        details = await provider.details(VIDEO_ID)
        assert details.clip.license.id == licenses.UNKNOWN
        assert details.renditions == ()
        found = (await self.search_with(provider, respx_mock, page)).clips[0]
        assert found.unusable_reason == coverr.NOT_MARKED_FREE

    async def test_details_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock, httpx.Response(404, json={"error": "Not found"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_rejected_key(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock, httpx.Response(401, json=load("error_401.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    async def test_details_other_status_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock, httpx.Response(400, text="bad"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_bad_shape(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock, {"id": VIDEO_ID, "duration": "long"})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_other_id_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_video(respx_mock, {**load(f"video_{VIDEO_ID}.json"), "id": "Other12345"})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND


# --- license goldens -------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"plain", "ai_generated", "premium", "sponsored"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = CoverrProvider.__new__(CoverrProvider)
    clip = provider._clip(coverr._Video.model_validate(case["input"]))
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_platform_license_flags() -> None:
    case = json.loads((GOLDENS / "plain.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert (lic.basis, lic.confidence) == (RightsBasis.PLATFORM_LICENSE, Confidence.SOURCE_DEFAULT)
    assert (lic.commercial_use, lic.derivatives_allowed, lic.attribution_required, lic.share_alike) == (True, True, True, False)
    assert lic.caveats == {Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA, Caveat.NO_ENDORSEMENT}
    assert lic.source_statement == coverr.SOURCE_STATEMENT
