import copy
import json
import time
import unicodedata
from pathlib import Path
from typing import Any, Final

import httpx
import pytest
import respx
from pydantic import JsonValue

from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient
from openfootage.licenses import PD_UNSPECIFIED, US_GOV_NOTE, US_GOV_PD
from openfootage.models import Caveat, Confidence, License, MediaType, RightsBasis
from openfootage.providers import commons
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.providers.commons import API_URL, CommonsProvider, clean_query
from tests.providers.contract import ProviderContract

FIXTURES: Final = Path(__file__).resolve().parents[1] / "fixtures" / "commons"
GOLDENS: Final = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "commons"
DETAILS_TITLE: Final = "Apollo 4 separation of interstage ring.webm"
IMAGE_TITLE: Final = "Port and lighthouse overnight storm with lightning in Port-la-Nouvelle.jpg"
SVG_TITLE: Final = "Lisbon Lighthouses.svg"
IMAGE_GOLDENS: Final = ("image_cc_by_sa", "svg_pd_usgov", "image_nonfree", "image_pd_algorithm")


def load(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


def search_body(*pages: dict[str, Any], next_offset: int | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"batchcomplete": True, "query": {"pages": list(pages)}}
    if next_offset is not None:
        body["continue"] = {"gsroffset": next_offset, "continue": "gsroffset||"}
    return body


def fixture_page(index: int) -> dict[str, Any]:
    pages: list[dict[str, Any]] = load("search_page.json")["query"]["pages"]
    return copy.deepcopy(next(p for p in pages if p["index"] == index))


def with_metadata(page: dict[str, Any], **values: str | None) -> dict[str, Any]:
    extmetadata = page["imageinfo"][0]["extmetadata"]
    for key, value in values.items():
        if value is None:
            extmetadata.pop(key, None)
        else:
            extmetadata[key] = {"value": value, "source": "commons-desc-page"}
    return page


class TestCommonsContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return CommonsProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        body: JsonValue = load("search_page.json")
        return body

    def empty_fixture(self) -> JsonValue:
        body: JsonValue = load("search_empty.json")
        return body

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_page.json")
        del body["query"]["pages"][0]["imageinfo"]
        return body, len(body["query"]["pages"])

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        respx_mock.get(API_URL, params__contains={"titles": f"File:{DETAILS_TITLE}"}).respond(200, json=load("details.json"))
        return DETAILS_TITLE

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(API_URL, params__contains={"generator": "search"}).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        return [{"gsroffset": str(offset), "gsrlimit": str(size), "gsrsearch": "apollo filetype:video", "gsrnamespace": "6"}]

    def error_200_fixture(self) -> JsonValue:
        body: JsonValue = load("error_too_busy.json")
        return body

    def image_search_fixture(self) -> JsonValue:
        body: JsonValue = load("image_search_page.json")
        return body

    def image_details_fixture(self, respx_mock: respx.MockRouter) -> str:
        respx_mock.get(API_URL, params__contains={"titles": f"File:{IMAGE_TITLE}"}).respond(200, json=load("image_details.json"))
        return IMAGE_TITLE

    def deep_paging_response(self) -> httpx.Response:
        return httpx.Response(200, json=load("error_offset_too_large.json"))

    # --- provider-specific checks ----------------------------------------------------------------------------------

    def search_request(
        self, offset: int = 0, size: int = 10, query: str = "apollo", media_type: MediaType = MediaType.VIDEO
    ) -> ProviderSearch:
        return ProviderSearch(
            query=query, offset=offset, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=media_type
        )

    async def test_pages_sorted_by_index(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        assert [c.clip_id for c in page.clips] == [
            "Restored Apollo 11 Moonwalk - Original NASA EVA Mission Video - Walking on the Moon.webm",
            "Mónica Mihánovich experiencia Apollo 11.webm",
            "Jack King's Apollo 11 Launch Commentary o4OBKOlgmfo.webm",
            "Apollo 11 Rare NASA Films from the National Archives.webm",
            "The Apollo 11 Mission (KSC-19990712-MH-NAS01-0001-The Apollo 11 Mission-B 3351).webm",
        ]
        assert page.native_count == 5
        assert page.exhausted is False

    async def test_clip_fields_mapped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        clip = page.clips[0]
        assert clip.title == "Restored Apollo 11 Moonwalk - Original NASA EVA Mission Video - Walking on the Moon"
        assert clip.duration_s == pytest.approx(10950.101)
        assert (clip.width, clip.height) == (1920, 1080)
        assert clip.creator == "NASA"
        assert clip.date == "Taken in July 1969"
        assert clip.description is not None and clip.description.startswith("Original Mission Video")
        assert clip.page_url.startswith("https://commons.wikimedia.org/wiki/File:Restored_Apollo_11")
        assert clip.thumbnail_url is not None and "utm_" not in clip.thumbnail_url
        assert clip.unusable_reason is None

    async def test_title_falls_back_to_filename(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = with_metadata(fixture_page(1), ObjectName=None, Artist=None, DateTimeOriginal="", ImageDescription=None)
        result = await self.search_with(provider, respx_mock, search_body(page))
        clip = result.clips[0]
        assert clip.title == "Restored Apollo 11 Moonwalk - Original NASA EVA Mission Video - Walking on the Moon"
        assert clip.creator is None
        assert clip.date is None
        assert clip.description is None
        assert result.exhausted

    async def test_page_without_imageinfo_is_counted_and_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body, native = self.unusable_item_fixture()
        page = await self.search_with(provider, respx_mock, body)
        assert page.native_count == native == 5
        unusable = [c for c in page.clips if c.unusable_reason]
        assert len(unusable) == 1
        assert unusable[0].unusable_reason == "no imageinfo"
        assert unusable[0].license.confidence is Confidence.UNKNOWN
        assert unusable[0].page_url == "https://commons.wikimedia.org/wiki/File:M%C3%B3nica_Mih%C3%A1novich_experiencia_Apollo_11.webm"

    async def test_page_without_title_becomes_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, search_body(fixture_page(1), {"pageid": 1, "ns": 6, "index": 2}))
        assert page.native_count == 2
        assert [c.unusable_reason is not None for c in page.clips] == [False, True]

    async def test_non_video_mediatype_is_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        item = fixture_page(1)
        item["imageinfo"][0]["mediatype"] = "AUDIO"
        page = await self.search_with(provider, respx_mock, search_body(item))
        assert page.clips[0].unusable_reason == "not a video (AUDIO)"

    async def test_file_prefix_and_nfc(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        item = fixture_page(2)
        item["title"] = unicodedata.normalize("NFD", item["title"])
        page = await self.search_with(provider, respx_mock, search_body(item))
        clip_id = page.clips[0].clip_id
        assert clip_id == "Mónica Mihánovich experiencia Apollo 11.webm"
        assert unicodedata.is_normalized("NFC", clip_id)
        assert not clip_id.startswith("File:")

    async def test_missing_query_is_exhausted_empty(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, {"batchcomplete": True, "continue": {"gsroffset": 5}})
        assert page.clips == ()
        assert page.exhausted

    @pytest.mark.parametrize("body", [[1, 2], {"query": {"pages": "nope"}}])
    async def test_unexpected_shape_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter, body: JsonValue) -> None:
        with pytest.raises(OpenFootageError) as exc:
            await self.search_with(provider, respx_mock, body)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_malformed_and_invalid_records_are_counted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        bad_title = {"pageid": 2, "ns": 6, "index": 2, "title": "File:a/b.webm"}
        page = await self.search_with(provider, respx_mock, search_body(fixture_page(1), "not a page", bad_title))  # type: ignore[arg-type]
        assert page.native_count == 3
        assert [c.unusable_reason is not None for c in page.clips] == [False, True, True]

    async def test_foreign_license_url_falls_back_to_canonical(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        lic = await self.license_of(provider, respx_mock, with_metadata(fixture_page(4), LicenseUrl="https://example.org/by/3.0"))
        assert lic.url == "https://creativecommons.org/licenses/by/3.0/"

    async def test_too_busy_is_retried_then_raised(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("error_too_busy.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(self.search_request())
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR
        assert route.call_count == 3

    async def test_offset_too_large_reports_deep_paging(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, self.deep_paging_response())
        page = await provider.search(self.search_request(offset=9_995))
        assert route.call_count == 1
        assert page.exhausted
        assert page.native_count == 0
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_offset_at_cap_makes_no_request(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(500))
        page = await provider.search(self.search_request(offset=10_000))
        assert route.call_count == 0
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_window_clamped_to_cap(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(self.search_request(offset=9_990, size=50))
        assert route.calls.last.request.url.params["gsrlimit"] == "10"

    async def test_search_params(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(self.search_request(query='moon filetype:bitmap -insource:"x y" intitle:z landing'))
        params = route.calls.last.request.url.params
        assert params["gsrsearch"] == "moon landing filetype:video"
        assert params["action"] == "query"
        assert params["format"] == "json"
        assert params["formatversion"] == "2"
        assert params["prop"] == "imageinfo"
        assert params["iiprop"] == "url|size|mime|mediatype|extmetadata"
        assert "NonFree" in params["iiextmetadatafilter"].split("|")
        assert params["iiextmetadatalanguage"] == "en"
        assert params["iiurlwidth"] == "320"

    # --- licenses ----------------------------------------------------------------------------------------------------

    async def license_of(self, provider: Provider, respx_mock: respx.MockRouter, item: dict[str, Any]) -> License:
        page = await self.search_with(provider, respx_mock, search_body(item))
        return page.clips[0].license

    async def test_cc_by_sa_with_html_artist_is_tasl(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        item = with_metadata(
            fixture_page(4),
            License="cc-by-sa-3.0",
            LicenseShortName="CC BY-SA 3.0",
            LicenseUrl="https://creativecommons.org/licenses/by-sa/3.0",
        )
        lic = await self.license_of(provider, respx_mock, item)
        assert lic.id == "CC-BY-SA-3.0"
        assert lic.confidence is Confidence.EXPLICIT_PER_ITEM
        assert lic.share_alike is True
        assert lic.attribution_text == (
            '"Apollo 11 Rare NASA Films from the National Archives" by US National Archives is licensed under CC BY-SA 3.0 '
            "(https://creativecommons.org/licenses/by-sa/3.0/). Source: "
            "https://commons.wikimedia.org/wiki/File:Apollo_11_Rare_NASA_Films_from_the_National_Archives.webm"
        )

    async def test_public_domain(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        lic = await self.license_of(provider, respx_mock, fixture_page(1))
        assert (lic.id, lic.basis, lic.commercial_use, lic.attribution_required) == (
            PD_UNSPECIFIED,
            RightsBasis.PD_UNSPECIFIED,
            True,
            False,
        )

    async def test_pd_usgov_nasa(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        lic = await self.license_of(provider, respx_mock, with_metadata(fixture_page(1), License="pd-usgov-nasa"))
        assert (lic.id, lic.basis, lic.jurisdiction_note) == (US_GOV_PD, RightsBasis.US_GOV_WORK, US_GOV_NOTE)

    async def test_pd_old_is_expired(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        lic = await self.license_of(provider, respx_mock, with_metadata(fixture_page(1), License="pd-old-70"))
        assert lic.basis is RightsBasis.PD_EXPIRED

    async def test_ported_cc_keeps_port_url(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        lic = await self.license_of(provider, respx_mock, fixture_page(2))
        assert lic.id == "CC-BY-2.5"
        assert lic.url == "https://creativecommons.org/licenses/by/2.5/ar/"

    async def test_nonfree_is_unknown(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        lic = await self.license_of(provider, respx_mock, with_metadata(fixture_page(4), NonFree="true"))
        assert lic.commercial_use is None
        assert lic.basis is RightsBasis.UNKNOWN
        assert lic.confidence is Confidence.UNKNOWN

    async def test_restrictions_become_caveats(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, load("search_restrictions.json"))
        lic = page.clips[0].license
        assert lic.caveats == {Caveat.TRADEMARK_INSIGNIA, Caveat.PUBLICITY_LIKENESS}
        assert lic.commercial_use is True
        assert lic.source_statement is None

    async def test_other_restrictions_kept_in_statement(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        lic = await self.license_of(provider, respx_mock, with_metadata(fixture_page(4), Restrictions="ngo|trademarked"))
        assert lic.caveats == {Caveat.TRADEMARK_INSIGNIA}
        assert lic.source_statement == "Restrictions: ngo"

    async def test_insignia_restriction_is_trademark_caveat(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        lic = await self.license_of(provider, respx_mock, with_metadata(fixture_page(4), Restrictions="insignia"))
        assert lic.caveats == {Caveat.TRADEMARK_INSIGNIA}
        assert lic.source_statement is None

    async def test_pd_textlogo_is_trademark_caveat(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        lic = await self.license_of(provider, respx_mock, with_metadata(fixture_page(4), License="pd-textlogo", Restrictions=None))
        assert lic.id == PD_UNSPECIFIED
        assert Caveat.TRADEMARK_INSIGNIA in lic.caveats

    async def test_description_is_capped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, search_body(with_metadata(fixture_page(4), ImageDescription="<b>x</b>" * 2000)))
        description = page.clips[0].description
        assert description is not None and len(description) <= 500

    @pytest.mark.parametrize(("index", "value", "expected"), [(1, "true", True), (4, "false", True), (1, "false", False)])
    async def test_attribution_required_only_stricter(
        self, provider: Provider, respx_mock: respx.MockRouter, index: int, value: str, expected: bool
    ) -> None:
        lic = await self.license_of(provider, respx_mock, with_metadata(fixture_page(index), AttributionRequired=value))
        assert lic.attribution_required is expected

    @pytest.mark.parametrize(
        ("index", "metadata", "expected"),
        [
            (4, {"License": None, "LicenseUrl": "https://creativecommons.org/publicdomain/zero/1.0/"}, ("CC0-1.0", RightsBasis.CC0, None)),
            (
                4,
                {"License": None, "LicenseUrl": "https://creativecommons.org/licenses/by-nc/4.0/deed.en"},
                ("CC-BY-NC-4.0", RightsBasis.CC_LICENSE, None),
            ),
            (1, {"License": None}, (PD_UNSPECIFIED, RightsBasis.PD_UNSPECIFIED, None)),
            (
                4,
                {"License": "copyrighted-free-use-x", "LicenseUrl": None, "LicenseShortName": "Custom terms"},
                ("LicenseRef-openfootage-unknown", RightsBasis.UNKNOWN, "Custom terms"),
            ),
            (
                4,
                {"License": None, "LicenseUrl": "https://example.org/terms", "LicenseShortName": ""},
                ("LicenseRef-openfootage-unknown", RightsBasis.UNKNOWN, None),
            ),
        ],
    )
    async def test_license_fallbacks(
        self,
        provider: Provider,
        respx_mock: respx.MockRouter,
        index: int,
        metadata: dict[str, str | None],
        expected: tuple[str, RightsBasis, str | None],
    ) -> None:
        lic = await self.license_of(provider, respx_mock, with_metadata(fixture_page(index), **metadata))
        assert (lic.id, lic.basis, lic.source_statement) == expected

    @pytest.mark.parametrize("golden", sorted(GOLDENS.glob("*.json")), ids=lambda p: p.stem)
    async def test_license_goldens(self, provider: Provider, respx_mock: respx.MockRouter, golden: Path) -> None:
        case = json.loads(golden.read_text(encoding="utf-8"))
        lic = await self.license_of(provider, respx_mock, case["page"])
        assert lic.model_dump(mode="json") | {"caveats": sorted(lic.caveats)} == case["expected"]

    def test_goldens_present(self) -> None:
        assert len(list(GOLDENS.glob("*.json"))) >= 5

    # --- details and downloads ---------------------------------------------------------------------------------------

    async def test_details_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        details = await provider.details(self.details_fixture(respx_mock))
        by_id = {r.id: r for r in details.renditions}
        assert list(by_id) == ["original", "webm-240p", "mov-360p", "webm-480p", "webm-1080p"]
        original = by_id["original"]
        assert original.url == "https://upload.wikimedia.org/wikipedia/commons/8/8f/Apollo_4_separation_of_interstage_ring.webm"
        assert (original.container, original.width, original.height, original.bytes) == ("webm", 1450, 1080, 13631259)
        assert by_id["mov-360p"].container == "mov"
        assert all("mpd" not in r.url for r in details.renditions)
        assert details.clip.clip_id == DETAILS_TITLE
        assert details.clip.duration_s == pytest.approx(37.866)

    async def test_resolve_best_and_smallest(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clip_id = self.details_fixture(respx_mock)
        best = await provider.resolve_download(clip_id, "best")
        smallest = await provider.resolve_download(clip_id, "smallest")
        chosen = await provider.resolve_download(clip_id, "mov-360p")
        assert (best.rendition.id, best.suggested_ext) == ("original", "webm")
        assert smallest.rendition.id == "webm-240p"
        assert chosen.suggested_ext == "mov"
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download(clip_id, "webm-4320p")
        assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND

    async def test_smallest_without_derivatives_is_original(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("details.json")
        page = body["query"]["pages"][0]
        del page["videoinfo"]
        page["imageinfo"][0]["mime"] = "application/ogg"
        respx_mock.get(API_URL, params__contains={"titles": f"File:{DETAILS_TITLE}"}).respond(200, json=body)
        target = await provider.resolve_download(DETAILS_TITLE, "smallest")
        assert (target.rendition.id, target.rendition.container) == ("original", "ogv")

    async def test_details_missing_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = {"batchcomplete": True, "query": {"pages": [{"ns": 6, "title": "File:Nope.webm", "missing": True}]}}
        respx_mock.get(API_URL, params__contains={"titles": "File:Nope.webm"}).respond(200, json=body)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("Nope.webm")
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_without_imageinfo_has_no_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = {"query": {"pages": [{"pageid": 3, "ns": 6, "title": "File:Odd.webm"}]}}
        respx_mock.get(API_URL, params__contains={"titles": "File:Odd.webm"}).respond(200, json=body)
        details = await provider.details("Odd.webm")
        assert details.renditions == ()
        assert details.clip.unusable_reason == "no imageinfo"
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download("Odd.webm", "best")
        assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND

    async def test_details_bad_shape_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(API_URL, params__contains={"titles": "File:Odd.webm"}).respond(200, json={"query": {"pages": []}})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("Odd.webm")
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_malformed_page_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(API_URL, params__contains={"titles": "File:Odd.webm"}).respond(200, json={"query": {"pages": ["x"]}})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("Odd.webm")
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_params(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = respx_mock.get(API_URL, params__contains={"titles": f"File:{DETAILS_TITLE}"}).respond(200, json=load("details.json"))
        await provider.details(DETAILS_TITLE)
        params = route.calls.last.request.url.params
        assert params["prop"] == "imageinfo|videoinfo"
        assert params["viprop"] == "derivatives"
        assert params["iiurlwidth"] == "3840"
        assert "generator" not in params

    async def test_video_clips_carry_video_media_type(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        assert {c.media_type for c in page.clips} == {MediaType.VIDEO}
        details = await provider.details(self.details_fixture(respx_mock))
        assert details.clip.media_type is MediaType.VIDEO
        assert details.clip.thumbnail_url is not None and "/330px-" in details.clip.thumbnail_url

    # --- image lane --------------------------------------------------------------------------------------------------

    async def image_page(self, provider: Provider, respx_mock: respx.MockRouter, body: JsonValue) -> list[Any]:
        self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(self.search_request(query="lighthouse", media_type=MediaType.IMAGE))
        return list(page.clips)

    async def test_image_search_params(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(self.search_request(query="lighthouse filetype:video", offset=5, size=20, media_type=MediaType.IMAGE))
        params = route.calls.last.request.url.params
        assert params["gsrsearch"] == "lighthouse filetype:bitmap|drawing"
        assert (params["gsroffset"], params["gsrlimit"], params["gsrnamespace"]) == ("5", "20", "6")
        assert params["iiurlwidth"] == "320"
        assert route.call_count == 1

    async def test_image_search_maps_bitmaps(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clips = await self.image_page(provider, respx_mock, load("image_search_page.json"))
        assert [c.clip_id for c in clips] == [
            "Leuchtturm in Westerheversand crop.jpg",
            "Osmussaar. Lighthouse..jpg",
            "2016-11-13 01 Kjeungskjær Lighthouse, Sør-Trøndelag, Norway.jpg",
            IMAGE_TITLE,
            "Point Reyes Lighthouse in December 2019.jpg",
        ]
        storm = clips[3]
        assert storm.media_type is MediaType.IMAGE
        assert storm.unusable_reason is None
        assert storm.duration_s is None
        assert (storm.width, storm.height) == (5681, 3196)
        assert storm.title == "Port and lighthouse overnight storm with lightning in Port-la-Nouvelle"
        assert storm.thumbnail_url is not None
        assert storm.thumbnail_url.startswith("https://thumb.wikimedia.org/") and "utm_" not in storm.thumbnail_url
        assert storm.license.id == "CC-BY-2.0"
        assert storm.license.confidence is Confidence.EXPLICIT_PER_ITEM

    async def test_image_search_maps_drawings(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clips = await self.image_page(provider, respx_mock, load("image_search_drawings.json"))
        assert all(c.media_type is MediaType.IMAGE and c.unusable_reason is None for c in clips)
        lisbon = next(c for c in clips if c.clip_id == SVG_TITLE)
        assert (lisbon.width, lisbon.height) == (934, 591)
        assert lisbon.thumbnail_url is not None and lisbon.thumbnail_url.endswith(".svg.png")

    @pytest.mark.parametrize(
        ("mediatype", "reason"), [("VIDEO", "not an image (VIDEO)"), ("AUDIO", "not an image (AUDIO)"), ("OFFICE", "not an image (OFFICE)")]
    )
    async def test_non_image_in_image_lane_is_unusable(
        self, provider: Provider, respx_mock: respx.MockRouter, mediatype: str, reason: str
    ) -> None:
        body = load("image_search_page.json")
        body["query"]["pages"][0]["imageinfo"][0]["mediatype"] = mediatype
        clips = await self.image_page(provider, respx_mock, body)
        assert len(clips) == 5
        assert [c.unusable_reason for c in clips if c.unusable_reason] == [reason]

    async def test_image_in_video_lane_is_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, load("image_search_page.json"))
        assert {c.unusable_reason for c in page.clips} == {"not a video (BITMAP)"}

    async def test_image_details_renditions(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        details = await provider.details(self.image_details_fixture(respx_mock))
        assert details.clip.media_type is MediaType.IMAGE
        assert details.clip.duration_s is None
        assert details.clip.thumbnail_url is not None and "/330px-" in details.clip.thumbnail_url
        by_id = {r.id: r for r in details.renditions}
        assert list(by_id) == ["original", "w3840", "w1920"]
        original = by_id["original"]
        assert original.url == (
            "https://upload.wikimedia.org/wikipedia/commons/c/c2/Port_and_lighthouse_overnight_storm_with_lightning_in_Port-la-Nouvelle.jpg"
        )
        assert (original.container, original.width, original.height, original.bytes) == ("jpg", 5681, 3196, 12455230)
        assert by_id["w3840"].url == (
            "https://thumb.wikimedia.org/wikipedia/commons/thumb/c/c2/Port_and_lighthouse_overnight_storm_with_lightning_in_Port-la-Nouvelle.jpg/"
            "3840px-Port_and_lighthouse_overnight_storm_with_lightning_in_Port-la-Nouvelle.jpg"
        )
        assert (by_id["w3840"].container, by_id["w3840"].width, by_id["w3840"].height) == ("jpg", 3840, 2160)
        assert by_id["w1920"].url.endswith("/1920px-Port_and_lighthouse_overnight_storm_with_lightning_in_Port-la-Nouvelle.jpg")
        assert (by_id["w1920"].width, by_id["w1920"].height) == (1920, 1080)

    async def test_image_best_and_smallest(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clip_id = self.image_details_fixture(respx_mock)
        best = await provider.resolve_download(clip_id, "best")
        smallest = await provider.resolve_download(clip_id, "smallest")
        assert (best.rendition.id, best.suggested_ext) == ("original", "jpg")
        assert smallest.rendition.id == "w1920"  # thumbnails have no known byte size; the smallest frame wins

    async def test_svg_renditions_are_png_thumbs(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(API_URL, params__contains={"titles": f"File:{SVG_TITLE}"}).respond(200, json=load("image_details_svg.json"))
        details = await provider.details(SVG_TITLE)
        by_id = {r.id: r for r in details.renditions}
        # A vector drawing is rasterised at any width, so both PNG sizes exist although the SVG is 934 px wide.
        assert list(by_id) == ["original", "w3840", "w1920"]
        assert by_id["original"].container == "svg"
        assert by_id["w3840"].url.endswith("/3840px-Lisbon_Lighthouses.svg.png")
        assert (by_id["w3840"].container, by_id["w3840"].height) == ("png", 2430)
        assert (by_id["w1920"].container, by_id["w1920"].height) == ("png", 1215)
        best = await provider.resolve_download(SVG_TITLE, "best")
        assert best.rendition.id == "w3840"  # SVG only by explicit id
        explicit = await provider.resolve_download(SVG_TITLE, "original")
        assert explicit.suggested_ext == "svg"

    async def test_narrow_bitmap_has_only_original(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("image_details.json")
        info = body["query"]["pages"][0]["imageinfo"][0]
        info["width"], info["height"] = 1920, 1080
        respx_mock.get(API_URL, params__contains={"titles": f"File:{IMAGE_TITLE}"}).respond(200, json=body)
        details = await provider.details(IMAGE_TITLE)
        assert [r.id for r in details.renditions] == ["original"]

    async def test_mid_width_bitmap_has_one_thumb(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("image_details.json")
        info = body["query"]["pages"][0]["imageinfo"][0]
        info["width"], info["height"] = 3000, None
        respx_mock.get(API_URL, params__contains={"titles": f"File:{IMAGE_TITLE}"}).respond(200, json=body)
        details = await provider.details(IMAGE_TITLE)
        assert [(r.id, r.height) for r in details.renditions] == [("original", None), ("w1920", None)]

    @pytest.mark.parametrize(
        ("mime", "thumburl", "expected"),
        [
            # A format no browser renders (DjVu, XCF) is not offered; its JPEG thumbnails are.
            ("image/vnd.djvu", "https://thumb.wikimedia.org/wikipedia/commons/thumb/a/ab/X.djvu/3840px-X.djvu.jpg", ["w3840", "w1920"]),
            (
                "image/tiff",
                "https://thumb.wikimedia.org/wikipedia/commons/thumb/a/ab/X.tif/lossy-page1-3840px-X.tif.jpg",
                ["original", "w3840", "w1920"],
            ),
            ("image/jpeg", None, ["original"]),
            ("image/x-xcf", "https://thumb.wikimedia.org/wikipedia/commons/thumb/a/ab/X.xcf/3840px-X.xcf.bmp", []),
        ],
    )
    async def test_image_rendition_formats(
        self, provider: Provider, respx_mock: respx.MockRouter, mime: str, thumburl: str | None, expected: list[str]
    ) -> None:
        body = load("image_details.json")
        info = body["query"]["pages"][0]["imageinfo"][0]
        info["mime"] = mime
        if thumburl is None:
            del info["thumburl"]
        else:
            info["thumburl"] = thumburl
        respx_mock.get(API_URL, params__contains={"titles": f"File:{IMAGE_TITLE}"}).respond(200, json=body)
        details = await provider.details(IMAGE_TITLE)
        assert [r.id for r in details.renditions] == expected

    async def test_details_of_audio_file_is_unusable_video(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("image_details.json")
        body["query"]["pages"][0]["imageinfo"][0]["mediatype"] = "AUDIO"
        respx_mock.get(API_URL, params__contains={"titles": f"File:{IMAGE_TITLE}"}).respond(200, json=body)
        details = await provider.details(IMAGE_TITLE)
        assert details.clip.media_type is MediaType.VIDEO
        assert details.clip.unusable_reason == "not a video (AUDIO)"

    @pytest.mark.parametrize("name", IMAGE_GOLDENS)
    async def test_image_license_goldens_in_image_lane(self, provider: Provider, respx_mock: respx.MockRouter, name: str) -> None:
        case = json.loads((GOLDENS / f"{name}.json").read_text(encoding="utf-8"))
        clips = await self.image_page(provider, respx_mock, search_body(case["page"]))
        lic = clips[0].license
        assert clips[0].media_type is MediaType.IMAGE
        assert lic.model_dump(mode="json") | {"caveats": sorted(lic.caveats)} == case["expected"]

    async def test_image_nonfree_and_restrictions_stay_restrictive(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = with_metadata(load("image_search_page.json")["query"]["pages"][0], NonFree="true", Restrictions="personality|insignia")
        lic = (await self.image_page(provider, respx_mock, search_body(page)))[0].license
        assert lic.commercial_use is None
        assert lic.confidence is Confidence.UNKNOWN
        assert lic.caveats == {Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA}

    async def test_pd_algorithm_is_ai_generated(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = with_metadata(load("image_search_page.json")["query"]["pages"][0], License="pd-algorithm", LicenseShortName="Public domain")
        lic = (await self.image_page(provider, respx_mock, search_body(page)))[0].license
        assert Caveat.AI_GENERATED in lic.caveats


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("apollo 11", "apollo 11"),
        ("filetype:bitmap moon", "moon"),
        ('-insource:"a b" moon', "moon"),
        ("File:Moon.webm landing", "landing"),
        ("  ", ""),
        ("deepcat:Space haswbstatement:P180=Q1 rocket", "rocket"),
        ("10:30 launch", "10:30 launch"),
    ],
)
def test_clean_query(query: str, expected: str) -> None:
    assert clean_query(query) == expected


def test_thumb_at() -> None:
    url = "https://thumb.wikimedia.org/wikipedia/commons/thumb/8/8c/A.svg/3840px-A.svg.png"
    assert commons.thumb_at(url, 1920) == "https://thumb.wikimedia.org/wikipedia/commons/thumb/8/8c/A.svg/1920px-A.svg.png"
    assert (
        commons.thumb_at("https://t.org/thumb/a/X.tif/lossy-page1-3840px-X.tif.jpg", 1920)
        == "https://t.org/thumb/a/X.tif/lossy-page1-1920px-X.tif.jpg"
    )
    assert commons.thumb_at("https://upload.wikimedia.org/wikipedia/commons/8/8c/A.jpg", 1920) is None
    assert commons.thumb_at("https://thumb.wikimedia.org/wikipedia/commons/thumb/8/8c/A.webm/330px--A.webm.jpg", 330) == (
        "https://thumb.wikimedia.org/wikipedia/commons/thumb/8/8c/A.webm/330px--A.webm.jpg"
    )


@pytest.mark.parametrize(
    ("mediatype", "expected"),
    [("BITMAP", MediaType.IMAGE), ("drawing", MediaType.IMAGE), ("VIDEO", MediaType.VIDEO), ("AUDIO", None), (None, None)],
)
def test_media_type_of(mediatype: str | None, expected: MediaType | None) -> None:
    assert commons.media_type_of(mediatype) is expected


def test_image_lane_declared() -> None:
    assert CommonsProvider.info.media_types == {MediaType.VIDEO, MediaType.IMAGE}
    assert CommonsProvider.info.download_host_suffixes == ("upload.wikimedia.org", "thumb.wikimedia.org")


def test_strip_tracking() -> None:
    assert commons.strip_tracking("https://upload.wikimedia.org/a.webm?utm_source=x&utm_campaign=y&utm_content=original") == (
        "https://upload.wikimedia.org/a.webm"
    )
    assert commons.strip_tracking("https://upload.wikimedia.org/a.webm?keep=1&utm_source=x") == "https://upload.wikimedia.org/a.webm?keep=1"
    assert commons.strip_tracking("//upload.wikimedia.org/a.webm") == "https://upload.wikimedia.org/a.webm"
    assert commons.strip_tracking("http://upload.wikimedia.org/a.webm") == "https://upload.wikimedia.org/a.webm"
