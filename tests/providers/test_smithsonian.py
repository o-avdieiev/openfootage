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
from openfootage.http import HttpClient
from openfootage.models import Confidence, License, MediaType, RightsBasis
from openfootage.providers import BUILTIN_PROVIDERS, smithsonian
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch, ServerFilter
from openfootage.providers.smithsonian import SmithsonianProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "smithsonian"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "smithsonian"
TEST_KEY = "test-key-not-real-smithsonian"
SEARCH_URL = "https://api.si.edu/openaccess/api/v1.0/search"
ROW_ID = "ld1-1643399486815-1643399503405-0"
CONTENT_URL = f"https://api.si.edu/openaccess/api/v1.0/content/{ROW_ID}"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def rows() -> list[Any]:
    result: list[Any] = load("search_locomotive.json")["response"]["rows"]
    return result


def search_body(records: list[Any], row_count: int = 2334) -> dict[str, Any]:
    body: dict[str, Any] = load("search_locomotive.json")
    body["response"]["rows"] = records
    body["response"]["rowCount"] = row_count
    return body


def search_request(offset: int = 0, size: int = 10, query: str = "locomotive") -> ProviderSearch:
    return ProviderSearch(
        query=query, offset=offset, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
    )


def route_content(respx_mock: respx.MockRouter, body: JsonValue | httpx.Response = None) -> respx.Route:
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load("content_john_bull.json"))
    return respx_mock.get(url__startswith=CONTENT_URL).mock(return_value=response)


def content_with(row: Any) -> dict[str, Any]:  # noqa: ANN401 - fixtures are edited freely in tests
    return {"status": 200, "responseCode": 1, "response": row}


class TestSmithsonianContract(ProviderContract):
    def settings(self) -> Settings:
        return Settings(smithsonian_api_key=SecretStr(TEST_KEY))

    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return SmithsonianProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        """A full page of 10: the three recorded rows cycled with distinct ids."""
        records = rows()
        result: JsonValue = search_body([{**records[i % 3], "id": f"{records[i % 3]['id']}-{i}"} for i in range(10)])
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        return search_body([*rows(), {"id": "../x"}]), 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_content(respx_mock)
        return ROW_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__startswith=SEARCH_URL).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        return [{"start": str(offset), "rows": str(size)}]

    def error_200_fixture(self) -> JsonValue:
        # Synthetic: any 200 body without response.rows is an error.
        return {"status": 500, "responseCode": 0, "message": "error"}

    def rejected_key_response(self) -> httpx.Response:
        return httpx.Response(403, json=load("error_403.json"))

    def deep_paging_response(self) -> httpx.Response:
        # Never requested: the provider stops at its assumed 10,000-row window.
        return httpx.Response(400, json={"error": "too deep"})

    # --- info --------------------------------------------------------------------------------------------------

    def test_info(self, provider: Provider) -> None:
        info = provider.info
        assert info.id == "smithsonian"
        assert info.requires_key == "OPENFOOTAGE_SMITHSONIAN_API_KEY"
        assert info.media_types == frozenset({MediaType.IMAGE})
        assert (info.max_page_size, info.max_offset) == (100, 10_000)
        assert info.server_side_filters == frozenset({ServerFilter.LICENSE})
        assert (info.max_concurrency, info.min_interval_s) == (1, 0.5)
        assert info.download_host_suffixes == ("ids.si.edu",)

    def test_registered(self) -> None:
        assert SmithsonianProvider in BUILTIN_PROVIDERS

    # --- search ------------------------------------------------------------------------------------------------

    async def test_search_maps_recorded_rows(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_locomotive.json")))
        page = await provider.search(search_request(size=3))
        params = route.calls.last.request.url.params
        assert params["q"] == "(locomotive) AND online_media_type:Images AND media_usage:CC0"
        assert (params["start"], params["rows"], params["api_key"]) == ("0", "3", TEST_KEY)
        assert (page.native_count, page.total, page.exhausted) == (3, 2334, False)
        pioneer, john_bull, cooper = page.clips
        assert pioneer.title == "Cumberland Valley Railroad Steam Locomotive, Pioneer"
        assert pioneer.creator == "Seth Wilmarth"
        assert pioneer.date == "1851"
        assert pioneer.page_url == "https://collections.si.edu/search/detail/edanmdm:nmah_875724"
        assert pioneer.thumbnail_url is not None and pioneer.thumbnail_url.startswith("https://ids.si.edu/")
        assert pioneer.media_type is MediaType.IMAGE
        assert pioneer.duration_s is None
        assert (john_bull.width, john_bull.height) == (7680, 5589)
        assert cooper.page_url == "https://collection.cooperhewitt.org/view/objects/asitem/id/154926"
        for clip in page.clips:
            assert clip.license.id == "CC0-1.0"
            assert clip.license.confidence is Confidence.EXPLICIT_PER_ITEM
        assert pioneer.license.attribution_text.startswith(
            '"Cumberland Valley Railroad Steam Locomotive, Pioneer" — courtesy National Museum of American History, '
            "via Smithsonian Open Access"
        )
        assert pioneer.license.source_statement == "Credit line: The Pennsylvania Railroad Company"

    async def test_window_and_exhaustion(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=search_body(rows(), row_count=23)))
        page = await provider.search(search_request(offset=20, size=3))
        assert route.calls.last.request.url.params["start"] == "20"
        assert page.exhausted

    async def test_page_size_is_capped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(size=500))
        assert route.calls.last.request.url.params["rows"] == "100"

    async def test_paging_cap(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=search_body(rows(), row_count=50_000)))
        page = await provider.search(search_request(offset=9_997, size=10))
        assert route.calls.last.request.url.params["rows"] == "3"
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]
        route.reset()
        page = await provider.search(search_request(offset=10_000))
        assert not route.calls
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("steam locomotive", "(steam locomotive) AND online_media_type:Images AND media_usage:CC0"),
            ('unitCode:NMAH OR (x) "y"', "(unitCode NMAH OR x y) AND online_media_type:Images AND media_usage:CC0"),
            ("***", "* AND online_media_type:Images AND media_usage:CC0"),
        ],
    )
    def test_search_query(self, query: str, expected: str) -> None:
        assert smithsonian.search_query(query) == expected

    async def test_rows_without_images_or_with_bad_shape(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        records = rows()
        records[0]["content"]["descriptiveNonRepeating"]["online_media"]["media"] = [{"type": "Sound"}, "odd"]
        records[1] = {"id": 5}
        del records[2]["content"]["descriptiveNonRepeating"]["online_media"]
        records.append({**rows()[0], "id": "x/y"})
        page = await self.search_with(provider, respx_mock, search_body(records))
        assert [c.unusable_reason for c in page.clips] == ["no image", "unusable record", "no image", "unusable record"]

    async def test_missing_optional_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        record = rows()[0]
        record["title"] = None
        record["url"] = "not an edan id"
        record["content"]["freetext"] = {}
        record["content"]["descriptiveNonRepeating"]["data_source"] = None
        media = record["content"]["descriptiveNonRepeating"]["online_media"]["media"][0]
        media["thumbnail"] = "http://ids.si.edu/x"
        page = await self.search_with(provider, respx_mock, search_body([record]))
        clip = page.clips[0]
        assert clip.title == "Smithsonian object ld1-1643399486815-1643399504077-0"
        assert clip.page_url == "https://www.si.edu/openaccess"
        assert (clip.creator, clip.date, clip.thumbnail_url) == (None, None, None)
        assert clip.license.id == "CC0-1.0"
        assert clip.license.source_statement is None
        assert "courtesy Smithsonian Open Access" in clip.license.attribution_text

    @pytest.mark.parametrize("status", [401, 403])
    async def test_bad_key_is_rejected(self, provider: Provider, respx_mock: respx.MockRouter, status: int) -> None:
        self.route_search(respx_mock, httpx.Response(status, json=load("error_403.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    async def test_429_is_rate_limited(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(429, headers={"Retry-After": "3600"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.RATE_LIMITED

    # --- licence rules -----------------------------------------------------------------------------------------

    @pytest.mark.parametrize(
        "edit",
        ["record_usage", "media_usage", "media_usage_missing", "object_rights", "copyright_note", "copyright_credit"],
    )
    async def test_non_cc0_evidence_gives_unknown(self, provider: Provider, respx_mock: respx.MockRouter, edit: str) -> None:
        record = rows()[2]
        content = record["content"]
        media = content["descriptiveNonRepeating"]["online_media"]["media"]
        if edit == "record_usage":
            content["descriptiveNonRepeating"]["metadata_usage"]["access"] = "Usage conditions apply"
        elif edit in ("media_usage", "media_usage_missing"):
            for item in media:
                if edit == "media_usage":
                    item["usage"]["access"] = "Usage conditions apply"
                else:
                    del item["usage"]
        elif edit == "object_rights":
            content["freetext"]["objectRights"] = [{"label": "Restrictions & Rights", "content": "Permission required"}]
        elif edit == "copyright_note":
            content["freetext"]["notes"].append({"label": "Notes", "content": "© 1960 The Artist Estate"})
        else:
            content["freetext"]["creditLine"] = [{"label": "Credit Line", "content": "Copyright The Photographer"}]
        page = await self.search_with(provider, respx_mock, search_body([record]))
        lic = page.clips[0].license
        assert lic.id == licenses.UNKNOWN
        assert lic.commercial_use is None
        assert lic.source_statement is not None and lic.source_statement.startswith("Not confirmed CC0")

    async def test_first_cc0_image_is_chosen(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        record = rows()[1]
        media = record["content"]["descriptiveNonRepeating"]["online_media"]["media"]
        media[0]["usage"]["access"] = "Usage conditions apply"
        page = await self.search_with(provider, respx_mock, search_body([record]))
        clip = page.clips[0]
        assert clip.license.id == "CC0-1.0"
        assert (clip.width, clip.height) == (media[1]["width"], media[1]["height"])

    # --- details -----------------------------------------------------------------------------------------------

    async def test_details_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_content(respx_mock)
        details = await provider.details(ROW_ID)
        assert route.calls.last.request.url.params["api_key"] == TEST_KEY
        assert details.clip.title == "Steam Locomotive, John Bull"
        assert [(r.id, r.container, r.width, r.height) for r in details.renditions] == [
            ("tif", "tif", 3000, 2183),
            ("jpg", "jpg", 7920, 5764),
            ("screen", "jpg", None, None),
        ]
        assert all(r.url.startswith("https://ids.si.edu/ids/download?id=NMAH-ET2013-16571") for r in details.renditions)
        assert (await provider.resolve_download(ROW_ID, "best")).rendition.id == "jpg"
        assert (await provider.resolve_download(ROW_ID, "tif")).suggested_ext == "tif"

    async def test_details_skips_unknown_or_off_host_resources(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("content_john_bull.json")
        media = body["response"]["content"]["descriptiveNonRepeating"]["online_media"]["media"][0]
        media["resources"] = [
            {"label": "High-resolution JPEG", "url": "https://evil.example/x.jpg"},
            {"label": "Mystery", "url": "https://ids.si.edu/ids/download?id=x"},
            "odd",
            {"label": "Screen Image", "url": "https://ids.si.edu/ids/download?id=a_screen"},
            {"label": "Screen Image", "url": "https://ids.si.edu/ids/download?id=b_screen"},
        ]
        route_content(respx_mock, body)
        details = await provider.details(ROW_ID)
        assert [(r.id, r.url) for r in details.renditions] == [("screen", "https://ids.si.edu/ids/download?id=a_screen")]

    @pytest.mark.parametrize(
        ("response", "code"),
        [
            (httpx.Response(404, json={"status": 404}), ErrorCode.CLIP_NOT_FOUND),
            (httpx.Response(403, json={"error": {"code": "API_KEY_INVALID"}}), ErrorCode.API_KEY_REJECTED),
            (httpx.Response(400, text="bad"), ErrorCode.UPSTREAM_ERROR),
            (httpx.Response(200, json=content_with({"id": ROW_ID, "content": 5})), ErrorCode.UPSTREAM_ERROR),
            (httpx.Response(200, json=content_with({"id": "ld1-1-2-3"})), ErrorCode.CLIP_NOT_FOUND),
            (httpx.Response(200, json=content_with({"id": ROW_ID})), ErrorCode.CLIP_NOT_FOUND),
        ],
    )
    async def test_details_errors(
        self, provider: Provider, respx_mock: respx.MockRouter, response: httpx.Response, code: ErrorCode
    ) -> None:
        route_content(respx_mock, response)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(ROW_ID)
        assert exc.value.code is code


# --- license goldens -------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"nmah_cc0", "cooper_hewitt_cc0", "usage_conditions"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = SmithsonianProvider.__new__(SmithsonianProvider)
    row = smithsonian._Row.model_validate(case["input"])
    image = smithsonian.primary_image(row)
    assert image is not None
    clip = provider._clip(row, image)
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_cc0_flags() -> None:
    case = json.loads((GOLDENS / "nmah_cc0.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert (lic.basis, lic.commercial_use, lic.derivatives_allowed, lic.attribution_required) == (RightsBasis.CC0, True, True, False)
