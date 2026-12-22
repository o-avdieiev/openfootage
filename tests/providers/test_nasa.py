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
from openfootage.models import Caveat, Confidence, License, MediaType, RightsBasis
from openfootage.providers import nasa
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.providers.nasa import NasaProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "nasa"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "nasa"
API = "https://images-api.nasa.gov"
SEARCH_Q = r"^https://images-api\.nasa\.gov/search\?(?:.*&)?q="
SEARCH_ID = r"^https://images-api\.nasa\.gov/search\?(?:.*&)?nasa_id="
METADATA_FILE = r"^https://images-assets\.nasa\.gov/(?:video|image)/.+/metadata\.json$"
JPL_ID = "JPL-20231227-M2020f-0001-Perseverance Rover Zooms in on Ancient Mars River"
KSC_ID = "KSC_69-71212-sRGB"
IMAGE_ID = "NHQ202409270001"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def route_details(
    respx_mock: respx.MockRouter,
    *,
    record: str = "search_by_id_jpl.json",
    asset: str = "asset_jpl.json",
    pointer: str = "metadata_location_jpl.json",
    metadata: JsonValue | httpx.Response = None,
) -> dict[str, respx.Route]:
    meta_response = metadata if isinstance(metadata, httpx.Response) else httpx.Response(200, json=metadata or load("metadata_jpl.json"))
    return {
        "record": respx_mock.get(url__regex=SEARCH_ID).respond(200, json=load(record)),
        "asset": respx_mock.get(url__startswith=f"{API}/asset/").respond(200, json=load(asset)),
        "pointer": respx_mock.get(url__startswith=f"{API}/metadata/").respond(200, json=load(pointer)),
        "metadata": respx_mock.get(url__regex=METADATA_FILE).mock(return_value=meta_response),
    }


def route_image_details(respx_mock: respx.MockRouter, *, metadata: JsonValue | httpx.Response = None) -> dict[str, respx.Route]:
    return route_details(
        respx_mock,
        record="search_by_id_image.json",
        asset="asset_image.json",
        pointer="metadata_location_image.json",
        metadata=metadata if metadata is not None else load("metadata_image.json"),
    )


def search_request(offset: int = 0, size: int = 10, media_type: MediaType = MediaType.VIDEO) -> ProviderSearch:
    return ProviderSearch(
        query="apollo", offset=offset, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=media_type
    )


class TestNasaContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return NasaProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_perseverance.json")
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_perseverance.json")
        items = body["collection"]["items"][:3]
        items.append({"href": "https://images-assets.nasa.gov/video/broken/collection.json", "data": []})
        body["collection"]["items"] = items
        return body, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_details(respx_mock)
        return JPL_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__regex=SEARCH_Q).mock(return_value=response)

    def image_search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_images.json")
        return result

    def image_details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_image_details(respx_mock)
        return IMAGE_ID

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        first, start = divmod(offset, size)
        pages = [first + 1] if start == 0 else [first + 1, first + 2]
        return [{"q": "apollo", "media_type": "video", "page": str(p), "page_size": str(size)} for p in pages]

    def error_200_fixture(self) -> JsonValue:
        # Synthetic: NASA was not seen serving errors with HTTP 200, but a body without "collection" is treated as one.
        return {"reason": "Service temporarily unavailable"}

    def deep_paging_response(self) -> httpx.Response:
        return httpx.Response(400, json=load("deep_paging_400.json"))

    # --- search ------------------------------------------------------------------------------------------------

    async def test_search_maps_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        assert page.native_count == 10
        assert page.total == 126
        assert page.exhausted is False
        clip = next(c for c in page.clips if c.clip_id == JPL_ID)
        assert clip.title == "Perseverance Rover Zooms in on Ancient Mars River"
        assert clip.date == "2023-12-27"
        assert clip.creator == "NASA"
        assert clip.duration_s is None
        assert clip.height is None
        assert clip.page_url == "https://images.nasa.gov/details/" + JPL_ID.replace(" ", "%20")
        assert clip.thumbnail_url is not None
        assert clip.thumbnail_url.startswith("https://images-assets.nasa.gov/video/JPL-20231227-M2020f-0001-Perseverance%20Rover")
        assert clip.thumbnail_url.endswith("~thumb.jpg")
        assert clip.description is not None
        assert clip.description.endswith("Credit: NASA/JPL-Caltech/ASU/MSSS; ESA/DLR/FU-Berlin")
        assert clip.license.caveats >= {Caveat.CONTRACTOR_MADE, Caveat.THIRD_PARTY_CONTENT}

    async def test_search_paging_across_two_native_pages(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page1, page2 = load("search_page1.json"), load("search_page2.json")
        route = respx_mock.get(url__regex=SEARCH_Q).mock(
            side_effect=lambda request: httpx.Response(200, json=page1 if request.url.params["page"] == "1" else page2)
        )
        page = await provider.search(search_request(offset=1, size=3))
        ids = [c.clip_id for c in page.clips]
        assert ids == [
            *(i["data"][0]["nasa_id"] for i in page1["collection"]["items"][1:]),
            page2["collection"]["items"][0]["data"][0]["nasa_id"],
        ]
        assert page.native_count == 3
        assert page.exhausted is False
        assert [c.request.url.params["page"] for c in route.calls] == ["1", "2"]

    async def test_no_next_link_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, load("search_credits.json"))
        assert page.exhausted
        assert page.native_count == len(page.clips) == 5

    async def test_page_size_is_capped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_empty.json")))
        await provider.search(search_request(size=500))
        assert route.calls.last.request.url.params["page_size"] == "100"

    async def test_non_video_record_and_bad_ids_are_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_credits.json")
        items = body["collection"]["items"]
        items[0]["data"][0]["media_type"] = "image"
        items[1]["data"][0]["nasa_id"] = "../etc/passwd"
        items[2] = {"href": "no data"}
        page = await self.search_with(provider, respx_mock, body)
        assert page.native_count == 5
        assert len(page.clips) == 5
        assert page.clips[0].unusable_reason == "not a video (image)"
        assert page.clips[0].media_type is MediaType.VIDEO
        assert [c.unusable_reason for c in page.clips[1:3]] == ["unusable record", "unusable record"]
        assert all(c.unusable_reason is None for c in page.clips[3:])

    async def test_missing_title_falls_back_to_id(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_credits.json")
        data = body["collection"]["items"][0]["data"][0]
        del data["title"], data["date_created"]
        page = await self.search_with(provider, respx_mock, body)
        assert page.clips[0].title == data["nasa_id"]
        assert page.clips[0].date is None

    async def test_nasa_id_with_spaces_is_url_encoded(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        routes = route_details(respx_mock)
        await provider.details(JPL_ID)
        asset_url = str(routes["asset"].calls.last.request.url)
        assert asset_url == f"{API}/asset/" + JPL_ID.replace(" ", "%20")
        assert " " not in str(routes["pointer"].calls.last.request.url)
        assert " " not in str(routes["metadata"].calls.last.request.url)
        assert routes["record"].calls.last.request.url.params["nasa_id"] == JPL_ID

    async def test_deep_paging_400_below_cap_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(400, json=load("deep_paging_400.json")))
        page = await provider.search(search_request(offset=500, size=10))
        assert route.called
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_beyond_cap_is_not_requested(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        page = await provider.search(search_request(offset=10_000, size=10))
        assert not route.called
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_400_on_first_page_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(400, json=load("deep_paging_400.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_400_without_reason_on_later_page_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(400, text="bad request"))
        with pytest.raises(OpenFootageError):
            await provider.search(search_request(offset=500))

    async def test_collection_without_items_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        with pytest.raises(OpenFootageError) as exc:
            await self.search_with(provider, respx_mock, {"collection": {"version": "1.1"}})
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    # --- details -----------------------------------------------------------------------------------------------

    async def test_details_reads_metadata(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_details(respx_mock)
        details = await provider.details(JPL_ID)
        assert details.clip.duration_s == 180.0
        assert (details.clip.width, details.clip.height) == (3840, 2160)
        assert [r.id for r in details.renditions] == ["orig", "large", "medium", "small", "mobile", "preview"]
        orig = details.renditions[0]
        assert (orig.width, orig.height, orig.bytes, orig.container) == (3840, 2160, 1632 * 1024**2, "mp4")
        assert all(r.url.startswith("https://images-assets.nasa.gov/video/") for r in details.renditions)
        assert all(" " not in r.url for r in details.renditions)
        assert details.renditions[4].url.endswith("Ancient%20Mars%20River~mobile.mp4")
        assert details.clip.license.source_statement is None

    async def test_details_with_rights_statement(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        metadata = {**load("metadata_jpl.json"), "XMP:Rights": "For copyright and restrictions refer to\nhttp://www.nasa.gov/x"}
        route_details(respx_mock, metadata=metadata)
        details = await provider.details(JPL_ID)
        assert details.clip.license.source_statement == "For copyright and restrictions refer to http://www.nasa.gov/x"

    async def test_details_survives_metadata_failure(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_details(respx_mock, metadata=httpx.Response(500))
        details = await provider.details(JPL_ID)
        assert details.clip.duration_s is None
        assert details.renditions[0].bytes is None
        assert details.renditions[0].id == "orig"

    @pytest.mark.parametrize("failure", ["pointer 500", "file 500", "file not an object", "off allowlist", "no location"])
    async def test_unread_metadata_lowers_the_confidence(self, provider: Provider, respx_mock: respx.MockRouter, failure: str) -> None:
        bodies: dict[str, JsonValue | httpx.Response] = {"file 500": httpx.Response(500), "file not an object": ["x"]}
        routes = route_image_details(respx_mock, metadata=bodies.get(failure))
        if failure == "pointer 500":
            routes["pointer"].respond(500)
        elif failure == "off allowlist":
            routes["pointer"].respond(200, json={"location": "https://evil.example/metadata.json"})
        elif failure == "no location":
            routes["pointer"].respond(200, json={})
        lic = (await provider.details(IMAGE_ID)).clip.license
        assert lic.confidence is Confidence.INFERRED
        assert lic.source_statement == nasa.UNCHECKED_STATEMENT

    @pytest.mark.parametrize("pointer", [{"location": "https://evil.example/metadata.json"}, {"nothing": True}])
    async def test_metadata_pointer_off_allowlist_is_ignored(
        self, provider: Provider, respx_mock: respx.MockRouter, pointer: dict[str, Any]
    ) -> None:
        routes = route_details(respx_mock)
        routes["pointer"].respond(200, json=pointer)
        details = await provider.details(JPL_ID)
        assert not routes["metadata"].called
        assert details.clip.duration_s is None

    async def test_details_older_record(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        routes = route_details(respx_mock, record="search_by_id.json", asset="asset.json", metadata=load("metadata.json"))
        routes["pointer"].respond(200, json={"location": f"https://images-assets.nasa.gov/video/{KSC_ID}/metadata.json"})
        details = await provider.details(KSC_ID)
        assert details.clip.duration_s == 84.0
        assert details.clip.creator == "James Bilbrey"
        assert details.renditions[0].bytes == 54 * 1000**2
        assert [r.id for r in details.renditions] == ["orig", "medium", "small", "mobile", "preview"]
        assert details.clip.license.commercial_use is True

    async def test_details_not_found_when_search_has_no_exact_match(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_details(respx_mock)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("JPL-20231227-M2020f-0001")  # a prefix matches upstream, but is not the same id
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_not_found_on_empty_search(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_details(respx_mock, record="search_by_id_empty.json")
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(KSC_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_not_found_on_asset_404(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        routes = route_details(respx_mock)
        routes["asset"].respond(404, json={"reason": "No AssetDB records for nasaid=x"})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(JPL_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_asset_500_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        routes = route_details(respx_mock)
        routes["asset"].respond(500)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(JPL_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_asset_entries_without_href_are_ignored(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        asset = load("asset_jpl.json")
        asset["collection"]["items"] += [{"rel": "x"}, {"href": 5}, "odd"]
        route_details(respx_mock)["asset"].respond(200, json=asset)
        assert len((await provider.details(JPL_ID)).renditions) == 6

    # --- downloads ---------------------------------------------------------------------------------------------

    async def test_best_is_orig_and_smallest_is_mobile(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_details(respx_mock)
        assert (await provider.resolve_download(JPL_ID, "best")).rendition.id == "orig"
        smallest = await provider.resolve_download(JPL_ID, "smallest")
        assert smallest.rendition.id == "mobile"
        assert smallest.suggested_ext == "mp4"
        assert (await provider.resolve_download(JPL_ID, "medium")).rendition.id == "medium"

    async def test_smallest_falls_back_to_preview(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        asset = load("asset_jpl.json")
        asset["collection"]["items"] = [i for i in asset["collection"]["items"] if "~mobile" not in i["href"]]
        route_details(respx_mock)["asset"].respond(200, json=asset)
        assert (await provider.resolve_download(JPL_ID, "smallest")).rendition.id == "preview"

    async def test_best_and_smallest_fall_back_to_generic_choice(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        asset = load("asset_jpl.json")
        asset["collection"]["items"] = [i for i in asset["collection"]["items"] if "~large.mp4" in i["href"]]
        route_details(respx_mock)["asset"].respond(200, json=asset)
        assert (await provider.resolve_download(JPL_ID, "smallest")).rendition.id == "large"
        assert (await provider.resolve_download(JPL_ID, "best")).rendition.id == "large"

    async def test_unknown_rendition(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_details(respx_mock)
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download(JPL_ID, "8k")
        assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND

    # --- images ------------------------------------------------------------------------------------------------

    async def test_image_search_sends_image_media_type(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=load("search_images.json")))
        await provider.search(search_request(size=5, media_type=MediaType.IMAGE))
        assert route.calls.last.request.url.params["media_type"] == "image"

    async def test_image_search_maps_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(200, json=load("search_images.json")))
        page = await provider.search(search_request(size=5, media_type=MediaType.IMAGE))
        assert page.native_count == 5
        assert page.total == 1522
        assert page.exhausted is False
        clip = page.clips[0]
        assert clip.clip_id == "jsc2007e034221"
        assert clip.media_type is MediaType.IMAGE
        assert clip.unusable_reason is None
        assert clip.duration_s is None
        assert (clip.width, clip.height) == (2341, 3072)  # from the rel=canonical (~orig) link
        assert clip.thumbnail_url == "https://images-assets.nasa.gov/image/jsc2007e034221/jsc2007e034221~thumb.jpg"
        assert clip.page_url == "https://images.nasa.gov/details/jsc2007e034221"
        assert clip.license.id == licenses.US_GOV_PD
        credited = page.clips[1]
        assert credited.creator == "NASA/Aubrey Gemignani"
        assert credited.license.commercial_use is True

    async def test_image_lane_marks_video_records_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_images.json")
        body["collection"]["items"][0]["data"][0]["media_type"] = "video"
        body["collection"]["items"][1]["data"][0]["media_type"] = "audio"
        self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(size=5, media_type=MediaType.IMAGE))
        assert page.clips[0].unusable_reason == "not an image (video)"
        assert page.clips[1].unusable_reason == "not an image (audio)"
        assert page.clips[0].media_type is MediaType.IMAGE
        assert all(c.unusable_reason is None for c in page.clips[2:])

    async def test_image_without_canonical_size_has_unknown_frame(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_images.json")
        for link in body["collection"]["items"][0]["links"]:
            link.pop("width", None)
            link.pop("height", None)
        self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(size=5, media_type=MediaType.IMAGE))
        assert (page.clips[0].width, page.clips[0].height) == (None, None)

    async def test_image_details(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        routes = route_image_details(respx_mock)
        details = await provider.details(IMAGE_ID)
        assert "media_type" not in routes["record"].calls.last.request.url.params  # the id alone names one record
        clip = details.clip
        assert clip.media_type is MediaType.IMAGE
        assert clip.duration_s is None
        assert (clip.width, clip.height) == (8256, 4019)
        assert [r.id for r in details.renditions] == ["orig", "large", "medium", "small"]
        orig, large, _medium, small = details.renditions
        assert (orig.container, orig.width, orig.height, orig.bytes) == ("jpg", 8256, 4019, 19_922_944)
        assert (large.width, large.height, large.bytes) == (1920, 934, 238_000)
        assert (small.width, small.height, small.bytes) == (640, 311, 32_000)
        assert all(r.url.startswith(f"https://images-assets.nasa.gov/image/{IMAGE_ID}/") for r in details.renditions)
        # NASA's own "For copyright and restrictions refer to <guidelines>" boilerplate is not a third-party notice.
        assert clip.license.id == licenses.US_GOV_PD
        assert clip.license.commercial_use is True
        assert clip.license.source_statement is not None
        assert clip.license.source_statement.startswith("(NASA/Keegan Barber) For copyright and restrictions refer to")

    async def test_image_best_and_smallest(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_image_details(respx_mock)
        best = await provider.resolve_download(IMAGE_ID, "best")
        assert (best.rendition.id, best.suggested_ext) == ("orig", "jpg")
        assert (await provider.resolve_download(IMAGE_ID, "smallest")).rendition.id == "small"
        assert (await provider.resolve_download(IMAGE_ID, "medium")).rendition.id == "medium"

    async def test_tiff_original_is_explicit_only(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        asset = load("asset_image.json")
        for item in asset["collection"]["items"]:
            item["href"] = item["href"].replace("~orig.jpg", "~orig.tif")
        record = load("search_by_id_image.json")
        for link in record["collection"]["items"][0]["links"]:
            link["href"] = link["href"].replace("~orig.jpg", "~orig.tif")
        routes = route_image_details(respx_mock)
        routes["asset"].respond(200, json=asset)
        routes["record"].respond(200, json=record)
        details = await provider.details(IMAGE_ID)
        assert details.renditions[0].container == "tif"
        assert (await provider.resolve_download(IMAGE_ID, "best")).rendition.id == "large"
        orig = await provider.resolve_download(IMAGE_ID, "orig")
        assert (orig.rendition.id, orig.suggested_ext) == ("orig", "tif")

    async def test_image_size_falls_back_to_metadata(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        record = load("search_by_id_image.json")
        record["collection"]["items"][0]["links"] = []
        routes = route_image_details(respx_mock)
        routes["record"].respond(200, json=record)
        details = await provider.details(IMAGE_ID)
        orig = details.renditions[0]
        assert (orig.width, orig.height, orig.bytes) == (8256, 4019, 19 * 1024**2)
        assert details.renditions[1].width is None
        assert details.clip.thumbnail_url is None

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("EXIF:Copyright", "© 2024 SpaceX"),
            ("IPTC:CopyrightNotice", "Copyright Lockheed Martin. For copyright and restrictions refer to http://www.nasa.gov/x"),
            ("AVAIL:Copyright", "Copyright 2019 Blue Sky Films"),
            ("XMP:Credit", "SpaceX"),
            ("IPTC:Credit", "NASA/JPL-Caltech"),
            ("AVAIL:UseRestrictions", "Not for commercial use"),
        ],
    )
    async def test_image_metadata_restrictive_evidence_wins(
        self, provider: Provider, respx_mock: respx.MockRouter, field: str, value: str
    ) -> None:
        metadata = {**load("metadata_image.json"), field: value}
        if field.endswith("Copyright") or field.endswith("CopyrightNotice"):
            del metadata["XMP:Rights"]
        route_image_details(respx_mock, metadata=metadata)
        lic = (await provider.details(IMAGE_ID)).clip.license
        assert lic.id == licenses.NASA_MEDIA_GUIDELINES
        assert lic.commercial_use is None
        assert lic.caveats & {Caveat.THIRD_PARTY_CONTENT, Caveat.CONTRACTOR_MADE}

    async def test_unrestricted_use_terms_stay_us_gov(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        metadata = {**load("metadata_image.json"), "AVAIL:UseRestrictions": "none", "AVAIL:Copyright": None}
        route_image_details(respx_mock, metadata=metadata)
        assert (await provider.details(IMAGE_ID)).clip.license.id == licenses.US_GOV_PD

    async def test_details_of_audio_record_is_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        record = load("search_by_id_image.json")
        record["collection"]["items"][0]["data"][0]["media_type"] = "audio"
        routes = route_image_details(respx_mock)
        routes["record"].respond(200, json=record)
        details = await provider.details(IMAGE_ID)
        assert details.clip.unusable_reason == "not a video or image (audio)"


# --- pure helpers ----------------------------------------------------------------------------------------------


def test_asset_parsing_ignores_captions_images_and_metadata() -> None:
    hrefs = [i["href"] for i in load("asset_jpl.json")["collection"]["items"]]
    assert any(h.endswith((".srt", ".jpg", "metadata.json")) for h in hrefs)
    assert sum(h.endswith("~orig.mp4") for h in hrefs) == 2
    provider = NasaProvider.__new__(NasaProvider)
    renditions = provider._renditions([*hrefs, "http://evil.example/x~orig.mp4", "http://images-assets.nasa.gov/a/b.vtt"], nasa._Metadata())
    assert [r.id for r in renditions] == ["orig", "large", "medium", "small", "mobile", "preview"]
    assert all(r.url.startswith("https://images-assets.nasa.gov/") for r in renditions)


def test_https_upgrade_and_path_encoding() -> None:
    assert (
        nasa._https("http://images-assets.nasa.gov/video/a b/a b~orig.mp4") == "https://images-assets.nasa.gov/video/a%20b/a%20b~orig.mp4"
    )
    assert nasa._https("https://images-assets.nasa.gov/video/x%20y/z.mp4") == "https://images-assets.nasa.gov/video/x%20y/z.mp4"
    assert nasa._https("https://images-assets.nasa.gov/video/NASA\u2019s/z.mp4").endswith("/NASA%E2%80%99s/z.mp4")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("0:03:00", 180.0), ("0:48:22", 2902.0), ("1:24", 84.0), ("12.5 s", 12.5), (7, 7.0), ("soon", None), ("1:x:3", None), (None, None)],
)
def test_parse_duration(value: JsonValue, expected: float | None) -> None:
    assert nasa.parse_duration(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("54 MB", 54_000_000),
        ("1632 MiB", 1632 * 1024**2),
        ("950 kB", 950_000),
        ("2.5 GB", 2_500_000_000),
        ("12 bytes", 12),
        ("12 parsecs", None),
        ("big", None),
        (12, None),
    ],
)
def test_parse_size(value: JsonValue, expected: int | None) -> None:
    assert nasa.parse_size(value) == expected


def test_metadata_numbers_as_strings_or_ints() -> None:
    meta = nasa._Metadata({"QuickTime:ImageWidth": "654", "QuickTime:ImageHeight": 480, "XMP:Rights": "  "})
    assert (meta.width, meta.height, meta.rights) == (654, 480, ())
    assert nasa._Metadata({"QuickTime:ImageWidth": 0, "QuickTime:ImageHeight": True}).width is None
    assert nasa._Metadata([1, 2]).duration_s is None


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Rover. Credit: NASA/JPL-Caltech", "NASA/JPL-Caltech"),
        ("Image credit: ESA\nMore text\nVideo Credit: NASA/Bill Ingalls.", "NASA/Bill Ingalls"),
        ("Credits: NASA/MSFC", "NASA/MSFC"),
        ("No credit line here", None),
        ("Credit: n/a", None),
        (None, None),
    ],
)
def test_credit_line(description: str | None, expected: str | None) -> None:
    assert nasa.credit_line(description) == expected


@pytest.mark.parametrize(
    ("credits", "expected"),
    [
        (["NASA/Bill Ingalls"], set()),
        (["NASA/Joel Kowsky", "NASA HQ", "NASA/Frank Michaux and Kim Shiflett"], set()),
        (["Universal Production Music"], set()),
        (["NASA/ESA"], {Caveat.THIRD_PARTY_CONTENT}),
        (["Michael McClare, Northrop Grumman"], {Caveat.THIRD_PARTY_CONTENT}),
        (["NASA/JPL-Caltech"], {Caveat.CONTRACTOR_MADE}),
        (["NASA JPL"], {Caveat.CONTRACTOR_MADE}),
        (["NASA/JPL-Caltech/ASU/MSSS"], {Caveat.CONTRACTOR_MADE, Caveat.THIRD_PARTY_CONTENT}),
        (["University of Arizona"], {Caveat.THIRD_PARTY_CONTENT}),
        ([None, ""], set()),
    ],
)
def test_credit_caveats(credits: list[str | None], expected: set[Caveat]) -> None:
    assert licenses.credit_caveats(credits) == expected


# --- license goldens -------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {
        "plain_nasa",
        "jpl",
        "esa_credit",
        "nasa_person_credit",
        "jpl_asu_msss",
        "image_plain",
        "image_esa_credit",
    }


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    provider = NasaProvider.__new__(NasaProvider)
    clip = provider._clip(nasa._NasaItem.model_validate(case["input"]))
    assert clip is not None
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))


def test_nasa_person_credit_stays_commercial() -> None:
    case = json.loads((GOLDENS / "nasa_person_credit.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert lic.basis is RightsBasis.US_GOV_WORK
    assert lic.commercial_use is True
    assert lic.confidence is Confidence.SOURCE_DEFAULT


def test_jpl_asu_msss_is_contractor_and_third_party() -> None:
    case = json.loads((GOLDENS / "jpl_asu_msss.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert lic.basis is RightsBasis.AGENCY_POLICY
    assert lic.caveats >= {Caveat.CONTRACTOR_MADE, Caveat.THIRD_PARTY_CONTENT}
    assert lic.commercial_use is None
    assert lic.confidence is Confidence.INFERRED


def test_downgrade_rate_over_recorded_fixtures() -> None:
    """Keeps the figure in docs/sources/nasa.md honest: 9 of 21 recorded search records are downgraded."""
    provider = NasaProvider.__new__(NasaProvider)
    names = ("search_perseverance.json", "search_credits.json", "search_page1.json", "search_page2.json")
    licenses = [
        clip.license
        for name in names
        for raw in load(name)["collection"]["items"]
        if (clip := provider._clip(nasa._NasaItem.model_validate(raw))) is not None
    ]
    downgraded = [lic for lic in licenses if lic.commercial_use is None]
    assert (len(downgraded), len(licenses)) == (9, 21)


# --- review fixes: JPL / contractor / third-party licences ---------------------------------------------------------


def _license_for(**data: str) -> License:
    record: dict[str, str] = {"nasa_id": "review-1", "title": "T", "media_type": "video", **data}
    provider = NasaProvider.__new__(NasaProvider)
    clip = provider._clip(nasa._NasaItem.model_validate({"data": [record]}))
    assert clip is not None
    return clip.license


@pytest.mark.parametrize(
    "data",
    [
        {"center": "JPL", "description": "Rover. Credit: NASA/JPL-Caltech"},
        {"center": "KSC", "description": "Launch. Credit: NASA/JPL-Caltech"},
        {"center": "GSFC", "description": "Image courtesy of ESA/Hubble."},
        {"center": "KSC", "description": "Atlas V launch. Image credit: ULA"},
        {"center": "GSFC", "description": "Webb image. Credit: NASA, ESA, CSA, STScI"},
    ],
)
def test_contractor_or_partner_credit_is_not_us_gov_pd(data: dict[str, str]) -> None:
    lic = _license_for(**data)
    assert lic.id == licenses.NASA_MEDIA_GUIDELINES
    assert lic.basis is RightsBasis.AGENCY_POLICY
    assert lic.commercial_use is None
    assert lic.derivatives_allowed is None
    assert lic.attribution_required is True
    assert lic.confidence is Confidence.INFERRED
    assert "public domain" not in lic.attribution_text.lower()
    assert lic.caveats & {Caveat.CONTRACTOR_MADE, Caveat.THIRD_PARTY_CONTENT}


def test_plain_nasa_credit_stays_us_gov_pd() -> None:
    lic = _license_for(center="JSC", description="Spacewalk. Credit: NASA/Bill Ingalls")
    assert lic.id == licenses.US_GOV_PD
    assert lic.commercial_use is True


def test_xmp_rights_copyright_is_third_party() -> None:
    provider = NasaProvider.__new__(NasaProvider)
    item = nasa._NasaItem.model_validate({"data": [{"nasa_id": "review-2", "title": "T", "media_type": "video", "center": "KSC"}]})
    clip = provider._clip(item, nasa._Metadata({"XMP:Rights": "Copyright SpaceX"}))
    assert clip is not None
    assert Caveat.THIRD_PARTY_CONTENT in clip.license.caveats
    assert clip.license.commercial_use is None
    assert clip.license.id == licenses.NASA_MEDIA_GUIDELINES


def test_description_copyright_notice_is_third_party() -> None:
    lic = _license_for(center="KSC", description="Footage © 2019 Blue Sky Films, used with permission.")
    assert Caveat.THIRD_PARTY_CONTENT in lic.caveats


def test_not_protected_by_copyright_phrase_stays_nasa() -> None:
    lic = _license_for(center="KSC", description="NASA material is not protected by copyright unless noted.")
    assert lic.id == licenses.US_GOV_PD


def test_description_is_html_stripped_and_capped() -> None:
    provider = NasaProvider.__new__(NasaProvider)
    record = {"nasa_id": "review-3", "title": "T", "media_type": "video", "description": "<p>Hello <b>world</b></p>" + "x" * 2000}
    clip = provider._clip(nasa._NasaItem.model_validate({"data": [record]}))
    assert clip is not None and clip.description is not None
    assert clip.description.startswith("Hello world")
    assert len(clip.description) <= 500


def test_image_esa_credit_author_is_the_credit_without_html() -> None:
    case = json.loads((GOLDENS / "image_esa_credit.json").read_text(encoding="utf-8"))
    lic = License.model_validate_json(json.dumps(case["expected"]))
    assert lic.id == licenses.NASA_MEDIA_GUIDELINES
    assert Caveat.THIRD_PARTY_CONTENT in lic.caveats
    assert "courtesy ESA/Hubble, NASA" in lic.attribution_text or "ESA/Hubble, NASA (" in lic.attribution_text
    assert "<" not in lic.attribution_text


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Credit: ESA/Hubble &amp; NASA  <b><a href='x'>NASA image use policy.</a></b>", "ESA/Hubble & NASA"),
        ("Photo Credit: (NASA/Keegan Barber)", "(NASA/Keegan Barber)"),
        ("Credit: NASA/Bill Ingalls", "NASA/Bill Ingalls"),
        ("No credit", None),
    ],
)
def test_display_credit(description: str, expected: str | None) -> None:
    assert nasa.display_credit(description) == expected


POINTER = "For copyright and restrictions refer to - http://www.nasa.gov/multimedia/guidelines/index.html"
BRAND_POINTER = "For copyright and restrictions refer to https://www.nasa.gov/nasa-brand-center/images-and-media/"


def _license_with_rights(rights: str, media_type: str, field: str = "XMP:Rights") -> License:
    provider = NasaProvider.__new__(NasaProvider)
    record = {"nasa_id": "review-b1", "title": "T", "media_type": media_type, "center": "HQ"}
    clip = provider._clip(nasa._NasaItem.model_validate({"data": [record]}), nasa._Metadata({field: rights}))
    assert clip is not None
    return clip.license


@pytest.mark.parametrize("media_type", ["video", "image"])
@pytest.mark.parametrize("field", ["XMP:Rights", "EXIF:Copyright", "IPTC:CopyrightNotice", "AVAIL:Copyright"])
@pytest.mark.parametrize(
    "rights",
    [
        f"ESA/Hubble. {POINTER}",
        f"Photo: SpaceX. {POINTER}",
        f"{POINTER} Courtesy of Getty Images",
        f"All rights reserved. {POINTER}",
        f"Not for commercial use. {POINTER}",
        f"Permission required. {POINTER}",
        f"{POINTER};(c)2019",
        f"{POINTER}|Copyright_ESA",
        f"{POINTER}_Copyright_ESA",
        f"{POINTER}?owner=ESA",
        f"(c) 2019 ESA. {POINTER}",
        f"NASA/Blue Sky Films {POINTER}",
        POINTER.replace("www.nasa.gov", "www.nasa.gov.evil.com"),
        POINTER.replace("www.nasa.gov", "example.com"),
        "For copyright and restrictions refer to http://www.nasa.gov/partners/esa-owns-this",
        "Blue Sky Films",
        "Robert Markowitz",
        "NASA/ESA",
        "NASA. Usage limited to editorial.",
    ],
)
def test_other_rights_text_is_never_permissive(rights: str, media_type: str, field: str) -> None:
    lic = _license_with_rights(rights, media_type, field)
    assert lic.id == licenses.NASA_MEDIA_GUIDELINES
    assert lic.commercial_use is None
    assert lic.confidence is Confidence.INFERRED


@pytest.mark.parametrize("media_type", ["video", "image"])
@pytest.mark.parametrize("rights", [POINTER, POINTER + ".", BRAND_POINTER, POINTER.replace(" - ", "\n"), "NASA", "NASA/Bill Ingalls"])
def test_guidelines_pointer_or_nasa_credit_alone_is_neutral(rights: str, media_type: str) -> None:
    lic = _license_with_rights(rights, media_type)
    assert lic.id == licenses.US_GOV_PD
    assert lic.commercial_use is True


@pytest.mark.parametrize(
    "credit",
    ["(NASA/Keegan Barber)", "Photo Credit: NASA/Bill Ingalls.", "Robert Markowitz / NASA-Johnson Space Center", "NASA and Mary E. Smith"],
)
def test_nasa_staff_credit_with_pointer_is_neutral_for_images_only(credit: str) -> None:
    assert _license_with_rights(f"{credit} {POINTER}", "image").commercial_use is True
    # v0.2 downgraded every video whose rights field held more than the pointer; that never gets looser.
    assert _license_with_rights(f"{credit} {POINTER}", "video").commercial_use is None


def test_restrictive_field_is_the_statement_shown() -> None:
    provider = NasaProvider.__new__(NasaProvider)
    item = nasa._NasaItem.model_validate({"data": [{"nasa_id": "review-b1", "title": "T", "media_type": "image"}]})
    clip = provider._clip(item, nasa._Metadata({"XMP:Rights": POINTER, "EXIF:Copyright": "ESA/Hubble"}))
    assert clip is not None
    assert clip.license.source_statement == "ESA/Hubble"
    assert "courtesy ESA/Hubble" in clip.license.attribution_text


@pytest.mark.parametrize("text", ["All rights reserved.", "Not for commercial use.", "Editorial use only, permission required."])
def test_restrictive_phrase_in_description_is_third_party(text: str) -> None:
    assert _license_for(center="KSC", description=f"Launch. {text}").commercial_use is None


def _license_with(fields: dict[str, JsonValue], media_type: str = "image") -> License:
    provider = NasaProvider.__new__(NasaProvider)
    item = nasa._NasaItem.model_validate({"data": [{"nasa_id": "review-r1", "title": "T", "media_type": media_type}]})
    clip = provider._clip(item, nasa._Metadata(fields))
    assert clip is not None
    return clip.license


@pytest.mark.parametrize("media_type", ["video", "image"])
@pytest.mark.parametrize("field", ["XMP:UsageTerms", "XMP:Instructions", "IPTC:SpecialInstructions", "XMP:Rights", "AVAIL:UseRestrictions"])
@pytest.mark.parametrize(
    "value",
    [
        "Not for commercial use",
        "Editorial use only",
        "Contact ESA before use",
        "MANDATORY CREDIT: (ESA/Hubble)",
        ["(c) 2019 ESA"],
        ["No commercial use"],
        ["Public domain", "No commercial use"],
        [["Not for commercial use"]],
        {"en": "All rights reserved"},
        {"en": "public domain"},
        [{"en": "public domain"}],
        2019,
        0,
        True,
        False,
    ],
)
def test_every_rights_field_and_value_type_counts(field: str, value: JsonValue, media_type: str) -> None:
    lic = _license_with({field: value}, media_type)
    assert lic.commercial_use is None
    assert lic.confidence is Confidence.INFERRED


@pytest.mark.parametrize("media_type", ["video", "image"])
@pytest.mark.parametrize(
    "fields",
    [
        # as recorded live on NHQ202202070002
        {"XMP:UsageTerms": "Released to Public", "XMP:Instructions": "MANDATORY CREDIT: (NASA/Bill Ingalls)\n"},
        {"IPTC:SpecialInstructions": "MANDATORY CREDIT: (NASA/Bill Ingalls)\r"},
        {"XMP:Rights": [POINTER, "NASA"], "XMP:UsageTerms": []},
        {"XMP:Rights": None, "AVAIL:UseRestrictions": ["none", ""]},
    ],
)
def test_recorded_harmless_usage_fields_are_neutral(fields: dict[str, JsonValue], media_type: str) -> None:
    lic = _license_with(fields, media_type)
    assert (lic.id, lic.commercial_use, lic.confidence) == (licenses.US_GOV_PD, True, Confidence.SOURCE_DEFAULT)


def test_credit_lists_are_read() -> None:
    assert _license_with({"XMP:Credit": ["NASA", "ESA"]}).commercial_use is None


@pytest.mark.parametrize("credit", ["NASA/Red Bull", "NASA/Virgin Orbit", "NASA/Rolls Royce", "NASA/Rolls-Royce"])
def test_two_word_companies_are_not_staff(credit: str) -> None:
    assert _license_with({"XMP:Rights": credit}).commercial_use is None
