import json
import time
from pathlib import Path
from typing import Final

import httpx
import pytest
import respx
from pydantic import JsonValue

from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient
from openfootage.licenses import RS_NOC_US, UNKNOWN, US_GOV_NOTE, US_GOV_PD
from openfootage.models import Caveat, Confidence, License, MediaType, RightsBasis
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch
from openfootage.providers.internet_archive import (
    FIELDS,
    SEARCH_URL,
    SORT,
    TRUSTED_COLLECTIONS,
    InternetArchiveProvider,
    escape_query,
    is_federal_creator,
    parse_runtime,
)
from tests.providers.contract import ProviderContract

FIXTURES: Final = Path(__file__).resolve().parents[1] / "fixtures" / "internet_archive"
GOLDENS: Final = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "internet_archive"
METADATA_URL: Final = "https://archive.org/metadata"


def load(name: str) -> JsonValue:
    result: JsonValue = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return result


def search_body(*docs: JsonValue, num_found: int | None = None) -> JsonValue:
    return {"response": {"numFound": len(docs) if num_found is None else num_found, "start": 0, "docs": list(docs)}}


def route_metadata(respx_mock: respx.MockRouter, clip_id: str, body: JsonValue) -> respx.Route:
    return respx_mock.get(f"{METADATA_URL}/{clip_id}").respond(200, json=body)


def image_request(query: str = "apollo", size: int = 10) -> ProviderSearch:
    return ProviderSearch(
        query=query, offset=0, size=size, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
    )


IMAGE_FILTER: Final = "mediatype:image AND collection:(nasa)"


class TestInternetArchiveContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return InternetArchiveProvider(http, settings)

    def search_fixture(self) -> JsonValue:
        return load("search_apollo.json")

    def empty_fixture(self) -> JsonValue:
        return load("search_empty.json")

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_apollo.json")
        assert isinstance(body, dict) and isinstance(body["response"], dict) and isinstance(body["response"]["docs"], list)
        unusable: JsonValue = {"title": "record without an identifier", "collection": ["prelinger"]}
        docs: list[JsonValue] = [*body["response"]["docs"][:3], unusable]
        return {"response": {"numFound": 999, "start": 0, "docs": docs}}, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_metadata(respx_mock, "AboutBan1935", load("metadata_AboutBan1935.json"))
        return "AboutBan1935"

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(SEARCH_URL).mock(return_value=response)

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        first_page = offset // size + 1
        return [{"page": str(first_page), "rows": str(size)}, {"page": str(first_page + 1), "rows": str(size)}]

    def error_200_fixture(self) -> JsonValue:
        return load("search_error_200.json")

    def image_search_fixture(self) -> JsonValue:
        return load("search_images_apollo.json")

    def image_details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_metadata(respx_mock, "sts110-361-004", load("metadata_sts110-361-004.json"))
        return "sts110-361-004"

    def deep_paging_response(self) -> httpx.Response:
        return httpx.Response(507, json=load("search_deep_paging_507.json"))

    # --- search request -------------------------------------------------------------------------------------------

    async def test_request_carries_query_filter_fields_and_both_sort_keys(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        await provider.search(self.request(provider.info))
        params = route.calls[0].request.url.params
        assert params["q"] == "(apollo) AND mediatype:movies AND collection:(prelinger OR FedFlix OR usgovfilms OR nasa)"
        assert params["sort[]"] == "downloads desc,identifier asc" == SORT
        assert params["fl[]"] == FIELDS
        assert params["output"] == "json"
        assert "opensource_movies" not in params["q"]

    def test_trusted_collections(self) -> None:
        assert TRUSTED_COLLECTIONS == ("prelinger", "FedFlix", "usgovfilms", "nasa")

    @pytest.mark.parametrize(
        ("raw", "escaped"),
        [
            ("title:foo", "title\\:foo"),
            ("cats AND dogs", "cats and dogs"),
            ("NOT this OR that", "not this or that"),
            ("ANDROID ORBIT", "ANDROID ORBIT"),
            (
                'a+b -c && d || !e (f) {g} [h] ^i "j" ~k *l ?m \\n /o',
                'a\\+b \\-c \\&\\& d \\|\\| \\!e \\(f\\) \\{g\\} \\[h\\] \\^i \\"j\\" \\~k \\*l \\?m \\\\n \\/o',
            ),
            ("  moon   landing ", "moon landing"),
        ],
    )
    def test_escape_query(self, raw: str, escaped: str) -> None:
        assert escape_query(raw) == escaped

    async def test_multi_word_query_needs_a_title_word(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        # Every word in some field (IA's default AND) and at least one in the title: the downloads sort otherwise ranks
        # popular films that mention the words only in passing ("Experiments in the Revival of Organisms").
        route = self.route_search(respx_mock, httpx.Response(200, json=self.empty_fixture()))
        request = ProviderSearch(query="apollo moon landing", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        await provider.search(request)
        assert route.calls[0].request.url.params["q"] == (
            "title:(apollo OR moon OR landing) AND (apollo moon landing) AND "
            "mediatype:movies AND collection:(prelinger OR FedFlix OR usgovfilms OR nasa)"
        )

    async def test_blank_query_searches_collections_only(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.empty_fixture()))
        request = ProviderSearch(query="   ", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        await provider.search(request)
        assert route.calls[0].request.url.params["q"] == "mediatype:movies AND collection:(prelinger OR FedFlix OR usgovfilms OR nasa)"

    # --- search mapping -------------------------------------------------------------------------------------------

    async def test_search_maps_recorded_fixture(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        assert page.native_count == 10
        assert page.total == 999
        assert not page.exhausted
        first = page.clips[0]
        assert first.clip_id == "EatforHe1954"
        assert first.title == "Eat for Health"
        assert first.creator == "Encyclopaedia Britannica Films"
        assert first.date == "1954-01-01"
        assert first.duration_s == 623.0
        assert first.height is None
        assert first.page_url == "https://archive.org/details/EatforHe1954"
        assert first.thumbnail_url == "https://archive.org/services/img/EatforHe1954"
        assert first.license.id == "CC-PDDC"
        assert Caveat.MUSIC_RIGHTS in first.license.caveats
        by_id = {clip.clip_id: clip for clip in page.clips}
        nasa = by_id["Apollo1116mmOnboardFilm"]
        assert nasa.license.basis is RightsBasis.US_GOV_WORK
        assert nasa.license.confidence is Confidence.COLLECTION_DEFAULT
        nara = by_id["gov.archives.arc.1257628"]
        assert nara.license.id == US_GOV_PD
        assert nara.license.confidence is Confidence.COLLECTION_DEFAULT

    async def test_email_creators_are_dropped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        clip = next(c for c in page.clips if c.clip_id.startswith("GMT137"))
        assert clip.creator is None
        assert all("@" not in (c.creator or "") for c in page.clips)

    async def test_list_fields_and_html_description(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        doc: JsonValue = {
            "identifier": "ListFields1950",
            "title": ["First title", "Second title"],
            "creator": ["Example Films", "someone@example.org", "Second Studio"],
            "description": ["<p>Line <b>one</b></p>", "line two"],
            "year": "1950",
            "collection": "prelinger",
        }
        page = await self.search_with(provider, respx_mock, search_body(doc))
        clip = page.clips[0]
        assert clip.title == "First title"
        assert clip.creator == "Example Films; Second Studio"
        assert clip.description == "Line one line two"
        assert clip.date == "1950"
        assert page.exhausted

    async def test_missing_title_falls_back_to_identifier_and_long_description_is_truncated(
        self, provider: Provider, respx_mock: respx.MockRouter
    ) -> None:
        doc: JsonValue = {"identifier": "NoTitle1950", "description": "x" * 2000, "collection": ["prelinger"]}
        page = await self.search_with(provider, respx_mock, search_body(doc))
        clip = page.clips[0]
        assert clip.title == "NoTitle1950"
        assert clip.description is not None and len(clip.description) == 500

    async def test_invalid_identifier_becomes_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        docs: list[JsonValue] = [
            {"identifier": "../escape", "title": "bad", "collection": ["prelinger"]},
            {"identifier": "good-one", "title": "good", "collection": ["prelinger"]},
        ]
        page = await self.search_with(provider, respx_mock, search_body(*docs))
        assert page.native_count == 2
        assert [c.unusable_reason for c in page.clips] == ["unsafe identifier", None]
        assert page.clips[1].clip_id == "good-one"

    async def test_exhausted_when_last_page_reaches_num_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        docs: list[JsonValue] = [{"identifier": f"item-{i}", "title": f"t{i}", "collection": ["prelinger"]} for i in range(10)]
        page = await self.search_with(provider, respx_mock, search_body(*docs, num_found=10))
        assert page.native_count == 10
        assert page.exhausted

    async def test_unexpected_shape_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        bodies: list[JsonValue] = [{"responseHeader": {}}, {"response": {"docs": "nope"}}, ["not", "an", "object"]]
        for body in bodies:
            respx_mock.reset()
            with pytest.raises(OpenFootageError) as exc:
                await self.search_with(provider, respx_mock, body)
            assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_deep_paging_error_body_with_200(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, load("search_deep_paging_507.json"), offset=10_000)
        assert page.exhausted
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_other_http_errors_are_raised(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(400, json={"error": "bad request"}))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(self.request(provider.info))
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    # --- details and downloads ------------------------------------------------------------------------------------

    async def test_details_filters_video_files(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        details = await provider.details(self.details_fixture(respx_mock))
        ids = [r.id for r in details.renditions]
        assert ids == [
            "AboutBan1935.avi",
            "AboutBan1935.mp4",
            "AboutBan1935.mpeg",
            "AboutBan1935.ogv",
            "AboutBan1935_512kb.mp4",
            "AboutBan1935_edit.mp4",
        ]
        mpeg = next(r for r in details.renditions if r.id == "AboutBan1935.mpeg")
        assert mpeg.url == "https://archive.org/download/AboutBan1935/AboutBan1935.mpeg"
        assert (mpeg.width, mpeg.height, mpeg.bytes) == (640, 480, 306617225)
        assert mpeg.container == "mpeg"
        assert mpeg.checksum == "md5:94f89cb386af8c0756b8851f5192abc1"
        clip = details.clip
        assert clip.duration_s == pytest.approx(663.99)
        assert (clip.width, clip.height) == (640, 480)
        assert clip.license.id == "CC-PDDC"
        assert Caveat.MUSIC_RIGHTS in clip.license.caveats
        assert clip.unusable_reason is None

    async def test_details_excludes_thumbs_directory(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body: JsonValue = {
            "metadata": {"identifier": "thumbs-only", "title": "T", "collection": "prelinger"},
            "files": [
                {"name": "thumbs-only.thumbs/clip.mp4", "format": "h.264", "source": "derivative", "size": "10"},
                {"name": "sub dir/clip #1.mp4", "format": "h.264", "source": "original", "size": "20", "length": "1:05"},
            ],
        }
        route_metadata(respx_mock, "thumbs-only", body)
        details = await provider.details("thumbs-only")
        assert [r.id for r in details.renditions] == ["sub dir/clip #1.mp4"]
        assert details.renditions[0].url == "https://archive.org/download/thumbs-only/sub%20dir/clip%20%231.mp4"
        assert details.renditions[0].checksum is None
        assert details.clip.duration_s == 65.0

    async def test_details_duration_falls_back_to_runtime(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body: JsonValue = {
            "metadata": {"identifier": "runtime-only", "title": "R", "collection": ["prelinger"], "runtime": "2:00"},
            "files": [{"name": "r.mp4", "format": "h.264", "source": "original", "length": "n/a", "width": "?", "height": "480"}],
        }
        route_metadata(respx_mock, "runtime-only", body)
        details = await provider.details("runtime-only")
        assert details.clip.duration_s == 120.0
        assert details.renditions[0].width is None
        assert details.renditions[0].height == 480

    async def test_details_not_found(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_metadata(respx_mock, "missing-item", load("metadata_not_found.json"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("missing-item")
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_bad_shape_and_error_body(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_metadata(respx_mock, "odd", {"metadata": {"title": "no identifier"}, "files": "x"})
        respx_mock.get(f"{METADATA_URL}/broken").respond(200, json={"error": "backend down"})
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("odd")
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR
        with pytest.raises(OpenFootageError) as exc:
            await provider.details("broken")
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_details_outside_trusted_collections_is_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body: JsonValue = {
            "metadata": {
                "identifier": "home-video-1",
                "title": "Home video",
                "collection": ["opensource_movies"],
                "licenseurl": "http://creativecommons.org/publicdomain/zero/1.0/",
            },
            "files": [{"name": "h.mp4", "format": "h.264", "source": "original", "size": "5"}],
        }
        route_metadata(respx_mock, "home-video-1", body)
        details = await provider.details("home-video-1")
        assert details.clip.unusable_reason == "not in an allowlisted Internet Archive collection"
        assert details.clip.license.id == UNKNOWN

    async def test_best_prefers_largest_original(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clip_id = self.details_fixture(respx_mock)
        best = await provider.resolve_download(clip_id, "best")
        assert best.rendition.id == "AboutBan1935.mpeg"
        assert best.suggested_ext == "mpeg"
        smallest = await provider.resolve_download(clip_id, "smallest")
        assert smallest.rendition.id == "AboutBan1935.avi"
        named = await provider.resolve_download(clip_id, "AboutBan1935.ogv")
        assert named.url == "https://archive.org/download/AboutBan1935/AboutBan1935.ogv"

    async def test_best_falls_back_to_largest_derivative(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body: JsonValue = {
            "metadata": {"identifier": "derived-only", "title": "D", "collection": ["nasa"]},
            "files": [
                {"name": "a.mp4", "format": "h.264", "source": "derivative", "size": "100", "height": "240"},
                {"name": "b.mp4", "format": "h.264 HD", "source": "derivative", "size": "900", "height": "720"},
                {"name": "c.mp3", "format": "MP3", "source": "original", "size": "5000"},
            ],
        }
        route_metadata(respx_mock, "derived-only", body)
        assert (await provider.resolve_download("derived-only", "best")).rendition.id == "b.mp4"

    async def test_rendition_not_in_item(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clip_id = self.details_fixture(respx_mock)
        for wanted in ("AboutBan1935.mp3", "../other/file.mp4", "AboutBan1935.thumbs/AboutBan1935_000001.jpg"):
            with pytest.raises(OpenFootageError) as exc:
                await provider.resolve_download(clip_id, wanted)
            assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND

    async def test_item_without_video_files_has_no_best(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body: JsonValue = {"metadata": {"identifier": "audio-only", "title": "A", "collection": ["prelinger"]}, "files": []}
        route_metadata(respx_mock, "audio-only", body)
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download("audio-only", "best")
        assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND

    # --- images (NASA collection only) ----------------------------------------------------------------------------

    async def test_image_lane_queries_the_nasa_collection_only(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.empty_fixture()))
        await provider.search(image_request())
        await provider.search(image_request("apollo moon landing"))
        await provider.search(image_request("  "))
        queries = [call.request.url.params["q"] for call in route.calls]
        assert queries == [
            f"(apollo) AND {IMAGE_FILTER}",
            f"title:(apollo OR moon OR landing) AND (apollo moon landing) AND {IMAGE_FILTER}",
            IMAGE_FILTER,
        ]
        assert "mediatype" in route.calls[0].request.url.params["fl[]"].split(",")

    async def test_image_search_maps_recorded_fixture(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(200, json=load("search_images_apollo.json")))
        page = await provider.search(image_request())
        assert page.native_count == 10
        assert page.total == 5499
        assert not page.exhausted
        assert all(c.media_type is MediaType.IMAGE and c.duration_s is None for c in page.clips)
        assert all(c.unusable_reason is None for c in page.clips)
        first = page.clips[0]
        assert first.clip_id == "MSFC-6900937"
        assert first.thumbnail_url == "https://archive.org/services/img/MSFC-6900937"
        assert first.license.id == US_GOV_PD
        assert first.license.confidence is Confidence.COLLECTION_DEFAULT
        # A photo by a Soviet photographer in the NASA collection is not a NASA work: unknown, never public domain.
        soviet = next(c for c in page.clips if c.clip_id == "GPN-2002-000167")
        assert soviet.license.id == UNKNOWN

    async def test_image_lane_marks_other_records_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        docs: list[JsonValue] = [
            {"identifier": "a-film", "title": "F", "mediatype": "movies", "creator": "NASA", "collection": ["nasa"]},
            {"identifier": "flickr-photo", "title": "P", "mediatype": "image", "collection": ["flickrcommons"], "rights": "Public Domain"},
            {"identifier": "fedflix-still", "title": "S", "mediatype": "image", "creator": "NASA", "collection": ["FedFlix"]},
            {"identifier": "nasa-photo", "title": "N", "creator": "NASA", "collection": ["nasa"]},
        ]
        self.route_search(respx_mock, httpx.Response(200, json=search_body(*docs)))
        clips = (await provider.search(image_request())).clips
        assert clips[0].unusable_reason == "not an image (movies)"
        assert clips[1].unusable_reason == clips[2].unusable_reason == "not in an allowlisted Internet Archive image collection"
        assert clips[1].license.id == clips[2].license.id == UNKNOWN
        assert clips[3].unusable_reason is None  # a record without mediatype takes the lane's type
        assert clips[3].media_type is MediaType.IMAGE

    async def test_video_lane_marks_image_records_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        doc: JsonValue = {"identifier": "nasa-photo", "title": "N", "mediatype": "image", "creator": "NASA", "collection": ["nasa"]}
        page = await self.search_with(provider, respx_mock, search_body(doc))
        assert page.clips[0].unusable_reason == "not a video (image)"
        assert page.clips[0].media_type is MediaType.VIDEO

    async def test_image_details_tiff_original_with_jpeg_derivative(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        clip_id = self.image_details_fixture(respx_mock)
        details = await provider.details(clip_id)
        clip = details.clip
        assert clip.media_type is MediaType.IMAGE
        assert clip.duration_s is None
        assert clip.unusable_reason is None
        assert clip.license.id == US_GOV_PD
        # The JPEG Thumb, the item tile and the .tif_meta.txt are not renditions.
        assert {r.id: (r.container, r.bytes) for r in details.renditions} == {
            "sts110-361-004.jpg": ("jpg", 1_113_260),
            "sts110-361-004.tif": ("tif", 17_573_292),
        }
        tif = next(r for r in details.renditions if r.container == "tif")
        assert tif.checksum is not None and tif.checksum.startswith("md5:")
        best = await provider.resolve_download(clip_id, "best")
        assert (best.rendition.id, best.suggested_ext) == ("sts110-361-004.jpg", "jpg")
        assert best.url == "https://archive.org/download/sts110-361-004/sts110-361-004.jpg"
        assert (await provider.resolve_download(clip_id, "smallest")).rendition.id == "sts110-361-004.jpg"
        assert (await provider.resolve_download(clip_id, "sts110-361-004.tif")).suggested_ext == "tif"

    async def test_image_details_hsf_photo(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_metadata(respx_mock, "HSF-photo-iss015e15670", load("metadata_HSF-photo-iss015e15670.json"))
        details = await provider.details("HSF-photo-iss015e15670")
        assert details.clip.media_type is MediaType.IMAGE
        assert [r.id for r in details.renditions] == ["iss015e15670.jpg"]
        assert details.renditions[0].url == "https://archive.org/download/HSF-photo-iss015e15670/iss015e15670.jpg"
        assert (await provider.resolve_download("HSF-photo-iss015e15670", "best")).rendition.id == "iss015e15670.jpg"

    async def test_image_details_outside_nasa_collection_is_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body: JsonValue = {
            "metadata": {"identifier": "fedflix-still", "mediatype": "image", "title": "S", "creator": "NASA", "collection": ["FedFlix"]},
            "files": [{"name": "s.jpg", "format": "JPEG", "source": "original", "size": "5"}],
        }
        route_metadata(respx_mock, "fedflix-still", body)
        details = await provider.details("fedflix-still")
        assert details.clip.media_type is MediaType.IMAGE
        assert details.clip.unusable_reason == "not in an allowlisted Internet Archive image collection"
        assert details.clip.license.id == UNKNOWN

    async def test_details_of_other_mediatypes_is_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body: JsonValue = {
            "metadata": {"identifier": "a-book", "mediatype": "texts", "title": "B", "creator": "NASA", "collection": ["nasa"]},
            "files": [{"name": "b.pdf", "format": "Text PDF", "source": "original", "size": "5"}],
        }
        route_metadata(respx_mock, "a-book", body)
        details = await provider.details("a-book")
        assert details.clip.unusable_reason == "not a video or image (texts)"
        assert details.renditions == ()

    async def test_image_without_web_renditions_falls_back_to_tiff(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body: JsonValue = {
            "metadata": {"identifier": "tiff-only", "mediatype": "image", "title": "T", "creator": "NASA", "collection": ["nasa"]},
            "files": [
                {"name": "t.tif", "format": "TIFF", "source": "original", "size": "50"},
                {"name": "t.jp2", "format": "JPEG 2000", "source": "derivative", "size": "20"},
            ],
        }
        route_metadata(respx_mock, "tiff-only", body)
        assert [r.id for r in (await provider.details("tiff-only")).renditions] == ["t.tif"]
        assert (await provider.resolve_download("tiff-only", "best")).rendition.id == "t.tif"


# --- pure helpers --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "seconds"),
    [
        ("11:03", 663.0),
        ("0:34:20", 2060.0),
        ("08:07:31", 29251.0),
        ("1h 21' 03\"", 4863.0),
        ("21' 49\"", 1309.0),
        ("49' 48\"", 2988.0),
        ("664.03", 664.03),
        ("", None),
        ("about ten minutes", None),
        ("1:75", None),
        (None, None),
    ],
)
def test_parse_runtime(raw: str | None, seconds: float | None) -> None:
    assert parse_runtime(raw) == seconds


@pytest.mark.parametrize(
    ("creator", "federal"),
    [
        ("United States. Army Signal Corps", True),
        ("U.S. Department of Agriculture", True),
        ("United States Department of the Interior", True),
        ("U.S. Dept. of Energy", True),
        ("U.S. Dept of Labor", True),
        ("U.S. Congress", True),
        ("U.S. House of Representatives", True),
        ("U.S. Senate", True),
        ("National Archives", True),
        ("National Archives and Records Administration", True),
        ("National Aeronautics and Space Administration", True),
        ("National Park Service", True),
        ("Federal Emergency Management Agency", True),
        ("Bureau of Radiological Health", True),
        ("NASA/Johnson Space Center", True),
        ("California Department of Transportation", False),
        ("University of X Department of Physics", False),
        ("Department of Health", False),
        ("Ohio Dept. of Natural Resources", False),
        ("The U.S. Pavilion", False),
        ("National Park Services Fan Club", False),
        ("Friends of the National Archives", False),
        ("U.S. Senatorial Club", False),
    ],
)
def test_is_federal_creator(creator: str, federal: bool) -> None:
    assert is_federal_creator(creator) is federal


# --- license goldens -----------------------------------------------------------------------------------------------


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert len(_golden_cases()) >= 15


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
@pytest.mark.respx(assert_all_mocked=True)
async def test_license_goldens(path: Path, respx_mock: respx.MockRouter) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    respx_mock.get(SEARCH_URL).respond(200, json=search_body(case["doc"]))
    provider = InternetArchiveProvider(HttpClient(httpx.AsyncClient()), Settings())
    lane = MediaType(case.get("lane", "video"))
    request = ProviderSearch(query="golden", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=lane)
    page = await provider.search(request)
    assert page.clips[0].media_type is lane
    lic = page.clips[0].license
    expected = case["expected"]
    assert lic.id == expected["id"]
    assert lic.basis == RightsBasis(expected["basis"])
    assert lic.confidence == Confidence(expected["confidence"])
    assert lic.commercial_use == expected["commercial_use"]
    assert sorted(lic.caveats) == expected["caveats"]
    if lic.basis is RightsBasis.US_GOV_WORK:
        assert lic.jurisdiction_note == US_GOV_NOTE
    if lic.id == RS_NOC_US:
        assert lic.jurisdiction_note is not None and "United States" in lic.jurisdiction_note
    assert lic.attribution_text.endswith(page.clips[0].page_url) or "license unknown" in lic.attribution_text


async def test_c_span_is_third_party_even_with_federal_creator(respx_mock: respx.MockRouter) -> None:
    doc: JsonValue = {"identifier": "org.c-span.12345-1", "title": "Floor", "creator": "U.S. Senate", "collection": ["FedFlix"]}
    respx_mock.get(SEARCH_URL).respond(200, json=search_body(doc))
    provider = InternetArchiveProvider(HttpClient(httpx.AsyncClient()), Settings())
    request = ProviderSearch(query="floor", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60)
    lic = (await provider.search(request)).clips[0].license
    assert Caveat.THIRD_PARTY_CONTENT in lic.caveats
    assert lic.commercial_use is None


async def test_source_statement_and_fav_lists_ignored(respx_mock: respx.MockRouter) -> None:
    doc: JsonValue = {
        "identifier": "StatementItem",
        "title": "S",
        "collection": ["fav-prelinger", "nasa"],
        "creator": "Example Studio",
        "rights": "<b>Public Domain</b>",
    }
    respx_mock.get(SEARCH_URL).respond(200, json=search_body(doc))
    provider = InternetArchiveProvider(HttpClient(httpx.AsyncClient()), Settings())
    request = ProviderSearch(query="s", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60)
    lic = (await provider.search(request)).clips[0].license
    assert Caveat.MUSIC_RIGHTS not in lic.caveats
    assert lic.source_statement == "Public Domain"
    assert lic.id == "LicenseRef-openfootage-pd-unspecified"


async def _license_for(respx_mock: respx.MockRouter, doc: JsonValue) -> License:
    respx_mock.get(SEARCH_URL).respond(200, json=search_body(doc))
    provider = InternetArchiveProvider(HttpClient(httpx.AsyncClient()), Settings())
    request = ProviderSearch(query="x", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60)
    return (await provider.search(request)).clips[0].license


async def test_ported_cc_license_keeps_its_url(respx_mock: respx.MockRouter) -> None:
    doc: JsonValue = {
        "identifier": "PortedBy",
        "title": "P",
        "collection": ["nasa"],
        "licenseurl": "http://creativecommons.org/licenses/by-sa/3.0/de/",
    }
    lic = await _license_for(respx_mock, doc)
    assert lic.id == "CC-BY-SA-3.0"
    assert lic.basis is RightsBasis.CC_LICENSE
    assert lic.url == "https://creativecommons.org/licenses/by-sa/3.0/de/"
    assert lic.attribution_required is True


async def test_unrecognised_license_url_falls_through_to_rights(respx_mock: respx.MockRouter) -> None:
    doc: JsonValue = {
        "identifier": "OddUrl",
        "title": "O",
        "collection": ["nasa"],
        "licenseurl": "https://example.org/my-license",
        "rights": "Public Domain",
    }
    lic = await _license_for(respx_mock, doc)
    assert lic.id == "LicenseRef-openfootage-pd-unspecified"
    assert lic.confidence is Confidence.UPLOADER_ASSERTED


@pytest.mark.respx(assert_all_mocked=True)
async def test_numeric_file_fields(respx_mock: respx.MockRouter) -> None:
    body: JsonValue = {
        "metadata": {"identifier": "numeric", "title": "N", "collection": ["nasa"]},
        "files": [{"name": "n.mp4", "format": "h.264", "source": "original", "size": 10, "width": 640, "height": 480, "length": 12.5}],
    }
    respx_mock.get(f"{METADATA_URL}/numeric").respond(200, json=body)
    provider = InternetArchiveProvider(HttpClient(httpx.AsyncClient()), Settings())
    details = await provider.details("numeric")
    assert (details.renditions[0].width, details.renditions[0].bytes) == (640, 10)
    assert details.clip.duration_s == 12.5


@pytest.mark.respx(assert_all_mocked=True)
async def test_fedflix_details_from_recorded_metadata(respx_mock: respx.MockRouter) -> None:
    respx_mock.get(f"{METADATA_URL}/gov.ntis.ava18185vnb1").respond(200, json=load("metadata_gov.ntis.ava18185vnb1.json"))
    provider = InternetArchiveProvider(HttpClient(httpx.AsyncClient()), Settings())
    details = await provider.details("gov.ntis.ava18185vnb1")
    assert [r.id for r in details.renditions] == [
        "gov.ntis.ava18185vnb1.mpeg",
        "gov.ntis.ava18185vnb1.ogv",
        "gov.ntis.ava18185vnb1_512kb.mp4",
    ]
    assert details.clip.license.id == US_GOV_PD
    assert details.clip.license.confidence is Confidence.COLLECTION_DEFAULT
    assert details.clip.description is not None and "<br" not in details.clip.description
    assert (await provider.resolve_download("gov.ntis.ava18185vnb1", "best")).rendition.id == "gov.ntis.ava18185vnb1.mpeg"
