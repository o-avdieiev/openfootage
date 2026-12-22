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
from openfootage.providers import dvids
from openfootage.providers.base import MetadataFilters, Provider, ProviderSearch, validate_clip_id
from openfootage.providers.dvids import DvidsProvider
from tests.providers.contract import ProviderContract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "dvids"
GOLDENS = Path(__file__).resolve().parents[1] / "fixtures" / "licenses" / "dvids"
API = "https://api.dvidshub.net"
TEST_KEY = "dvids-test-key-not-real"
VIDEO_ID = "284392"
IMAGE_ID = "image-366678"


def load(name: str) -> Any:  # noqa: ANN401 - fixtures are edited freely in tests
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def search_request(
    offset: int = 0, size: int = 10, filters: MetadataFilters | None = None, media_type: MediaType = MediaType.VIDEO
) -> ProviderSearch:
    return ProviderSearch(
        query="apollo",
        offset=offset,
        size=size,
        filters=filters or MetadataFilters(),
        deadline=time.monotonic() + 60,
        media_type=media_type,
    )


def route_asset(respx_mock: respx.MockRouter, body: JsonValue | httpx.Response = None) -> respx.Route:
    response = body if isinstance(body, httpx.Response) else httpx.Response(200, json=body or load("asset_video_284392.json"))
    return respx_mock.get(url__startswith=f"{API}/asset").mock(return_value=response)


class TestDvidsContract(ProviderContract):
    def make_provider(self, http: HttpClient, settings: Settings) -> Provider:
        return DvidsProvider(http, settings)

    def settings(self) -> Settings:
        return Settings(dvids_api_key=SecretStr(TEST_KEY))

    def search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_video.json")
        return result

    def empty_fixture(self) -> JsonValue:
        result: JsonValue = load("search_empty.json")
        return result

    def unusable_item_fixture(self) -> tuple[JsonValue, int]:
        body = load("search_video.json")
        body["results"] = [*body["results"][:3], {"id": "image:366678", "type": "image", "title": "Tanks"}]
        return body, 4

    def details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_asset(respx_mock)
        return VIDEO_ID

    def route_search(self, respx_mock: respx.MockRouter, response: httpx.Response) -> respx.Route:
        return respx_mock.get(url__startswith=f"{API}/search").mock(return_value=response)

    def image_search_fixture(self) -> JsonValue:
        result: JsonValue = load("search_images.json")
        return result

    def image_details_fixture(self, respx_mock: respx.MockRouter) -> str:
        route_asset(respx_mock, load("asset_image_366678.json"))
        return IMAGE_ID

    def expected_native_params(self, offset: int, size: int) -> list[dict[str, str]]:
        first, start = divmod(offset, size)
        pages = [first + 1] if start == 0 else [first + 1, first + 2]
        return [{"q": "apollo", "type": "video", "page": str(p), "max_results": str(size)} for p in pages]

    def error_200_fixture(self) -> JsonValue:
        # Synthetic: an "errors" element served with HTTP 200 (DVIDS documents it for HTTP 400).
        result: JsonValue = load("error_400.json")
        return result

    def deep_paging_response(self) -> httpx.Response:
        # Past page * max_results = 1000 DVIDS silently answers the last valid page; the provider never asks for it.
        return httpx.Response(200, json=load("search_video.json"))

    def rejected_key_response(self) -> httpx.Response:
        return httpx.Response(403, json=load("error_403_bad_key.json"))

    # --- search ------------------------------------------------------------------------------------------------

    async def test_search_maps_fields(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        page = await self.search_with(provider, respx_mock, self.search_fixture())
        assert page.native_count == 10
        assert page.total == 1000
        assert page.exhausted is False
        clip = page.clips[0]
        assert clip.clip_id == "638996"
        assert clip.title == "Disney and Veterans"
        assert clip.duration_s == 157.0
        assert clip.height is None
        assert clip.date == "2018-11-08"
        assert clip.creator == "Robert Buchwald"
        assert clip.page_url == "https://www.dvidshub.net/video/638996/disney-and-veterans"
        assert clip.thumbnail_url == "https://d1ldvf68ux039x.cloudfront.net/thumbs/frames/video/1811/638996/640w_q95.jpg"
        assert clip.description == "America's military veterans bring many skills to the workforce."
        assert clip.license.id == licenses.US_GOV_PD
        assert clip.license.confidence is Confidence.INFERRED
        assert clip.license.source_statement == dvids.DOW_STATEMENT
        assert page.clips[2].creator == "U.S. Coast Guard District 7"  # no credit: the unit

    async def test_search_sends_key_and_params(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.empty_fixture()))
        await provider.search(search_request(size=500))
        params = route.calls.last.request.url.params
        assert params["api_key"] == TEST_KEY
        assert params["max_results"] == "50"
        assert params["thumb_width"] == "640"
        assert "hd" not in params
        assert "from_duration" not in params
        assert "to_duration" not in params

    async def test_search_server_side_filters(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.empty_fixture()))
        filters = MetadataFilters(min_height=1080, min_duration_s=10.5, max_duration_s=60.2)
        await provider.search(search_request(filters=filters))
        params = route.calls.last.request.url.params
        assert (params["hd"], params["from_duration"], params["to_duration"]) == ("1", "10", "61")
        await provider.search(search_request(filters=MetadataFilters(min_height=480)))
        assert "hd" not in route.calls.last.request.url.params

    async def test_non_video_and_bad_ids_are_unusable(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_video.json")
        body["results"][0]["id"] = "image:1"
        body["results"][1]["id"] = "video:../x"
        body["results"][2] = "odd"
        body["results"][3]["type"] = "audio"
        page = await self.search_with(provider, respx_mock, body)
        assert len(page.clips) == page.native_count == 10
        assert all(c.unusable_reason for c in page.clips[:4])
        assert all(c.unusable_reason is None for c in page.clips[4:])

    async def test_missing_title_falls_back_and_thumbnail_object(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_video.json")
        record = body["results"][0]
        del record["title"], record["date"], record["url"]
        record["thumbnail"] = {"url": "https://d1ldvf68ux039x.cloudfront.net/x.jpg", "width": 640}
        body["results"][1]["thumbnail"] = "http://insecure.example/x.jpg"
        page = await self.search_with(provider, respx_mock, body)
        clip = page.clips[0]
        assert clip.title == "DVIDS video 638996"
        assert clip.date is None
        assert clip.page_url == "https://www.dvidshub.net/video/638996"
        assert clip.thumbnail_url == "https://d1ldvf68ux039x.cloudfront.net/x.jpg"
        assert page.clips[1].thumbnail_url is None

    async def test_offsite_page_url_is_replaced(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_video.json")
        body["results"][0]["url"] = "https://evil.example/video/638996"
        page = await self.search_with(provider, respx_mock, body)
        assert page.clips[0].page_url == "https://www.dvidshub.net/video/638996"

    async def test_short_page_is_exhausted(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_video.json")
        body["results"] = body["results"][:4]
        route = self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(offset=3, size=5))
        assert route.call_count == 1
        assert page.exhausted is True
        assert page.native_count == 1

    async def test_results_not_a_list_is_an_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        with pytest.raises(OpenFootageError) as exc:
            await self.search_with(provider, respx_mock, {"page_info": {}, "results": {"id": "video:1"}})
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_http_400_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(400, json=load("error_400.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR

    async def test_missing_key_403_is_rejected(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        self.route_search(respx_mock, httpx.Response(403, json=load("error_403_no_key.json")))
        with pytest.raises(OpenFootageError) as exc:
            await provider.search(search_request())
        assert exc.value.code is ErrorCode.API_KEY_REJECTED

    # --- deep paging: past page * max_results = 1000 DVIDS silently repeats the last valid page ------------------

    async def test_page_ending_past_1000_is_never_requested(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = self.route_search(respx_mock, httpx.Response(200, json=self.search_fixture()))
        page = await provider.search(search_request(offset=1000, size=10))
        assert not route.called
        assert page.exhausted
        assert page.clips == ()
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_second_page_past_cap_is_not_requested(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_video.json")
        body["results"] = body["results"] * 3  # 30 records
        route = self.route_search(respx_mock, httpx.Response(200, json=body))
        # Window 975..1004 with size 30: page 33 (960..989) is valid, page 34 (990..1019) ends past 1000.
        page = await provider.search(search_request(offset=975, size=30))
        assert [c.request.url.params["page"] for c in route.calls] == ["33"]
        assert page.exhausted
        assert page.native_count == 15
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_page_ending_exactly_at_1000_is_last(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_video.json")
        route = self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(offset=990, size=10))
        assert route.calls.last.request.url.params["page"] == "100"
        assert page.exhausted
        assert page.native_count == 10
        assert [w.code for w in page.warnings] == [ErrorCode.DEEP_PAGING_LIMIT]

    async def test_cap_reached_with_small_total_has_no_warning(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("search_video.json")
        body["page_info"]["total_results"] = 995
        self.route_search(respx_mock, httpx.Response(200, json=body))
        page = await provider.search(search_request(offset=990, size=10))
        assert page.exhausted
        assert page.warnings == ()

    # --- details -----------------------------------------------------------------------------------------------

    async def test_details_maps_asset(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route = route_asset(respx_mock)
        details = await provider.details(VIDEO_ID)
        params = route.calls.last.request.url.params
        assert params["id"] == "video:284392"
        assert params["api_key"] == TEST_KEY
        clip = details.clip
        assert clip.title == "Walt Peters - Ramblin' Country Man"
        assert clip.duration_s == 396.0
        assert (clip.width, clip.height) == (1280, 720)
        assert clip.creator == "Sgt. Stephen Dornbos"
        assert clip.date == "2013-01-11"
        assert clip.thumbnail_url == "https://d1ldvf68ux039x.cloudfront.net/thumbs/frames/video/1303/284392/122x92_q95.jpg"
        assert clip.license.id == licenses.US_GOV_PD
        assert "courtesy Sgt. Stephen Dornbos, via DVIDS" in clip.license.attribution_text
        assert [r.id for r in details.renditions] == ["274p-300", "406p-800", "406p-1500", "720p-3000", "720p-9173"]
        top = details.renditions[-1]
        assert (top.width, top.height, top.bytes, top.container) == (1280, 720, 469871403, "mp4")
        assert all(r.url.startswith("https://d34w7g4gy10iej.cloudfront.net/video/") for r in details.renditions)

    async def test_best_and_smallest(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_asset(respx_mock)
        assert (await provider.resolve_download(VIDEO_ID, "best")).rendition.id == "720p-9173"
        smallest = await provider.resolve_download(VIDEO_ID, "smallest")
        assert smallest.rendition.id == "274p-300"
        assert smallest.suggested_ext == "mp4"
        assert (await provider.resolve_download(VIDEO_ID, "406p-800")).rendition.id == "406p-800"

    async def test_unknown_rendition(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_asset(respx_mock)
        with pytest.raises(OpenFootageError) as exc:
            await provider.resolve_download(VIDEO_ID, "8k")
        assert exc.value.code is ErrorCode.RENDITION_NOT_FOUND

    async def test_files_are_filtered_and_deduped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("asset_video_284392.json")
        files = body["results"]["files"]
        files.append(dict(files[0]))  # duplicate id 274p-300
        files.append({**files[1], "src": "https://evil.example/x.mp4"})
        files.append({**files[1], "src": "https://cloudfront.net/x.mp4"})
        files.append({**files[1], "type": "image/jpeg", "src": "https://d34w7g4gy10iej.cloudfront.net/x.jpg"})
        files.append({"src": "http://d34w7g4gy10iej.cloudfront.net/video/a/b.mov", "type": "video/quicktime"})
        files.append({"type": "video/mp4"})
        files.append("odd")
        files.append({"src": "https://d34w7g4gy10iej.cloudfront.net/video/a/c.mp4", "height": 1080})
        files.append({"src": "https://d34w7g4gy10iej.cloudfront.net/video/a/c.avi", "type": "video/x-msvideo"})
        route_asset(respx_mock, body)
        details = await provider.details(VIDEO_ID)
        ids = [r.id for r in details.renditions]
        assert ids == ["274p-300", "406p-800", "406p-1500", "720p-3000", "720p-9173", "file-9", "file-12"]
        assert details.renditions[-1].container == "mp4"
        extra = details.renditions[-2]
        assert extra.url == "https://d34w7g4gy10iej.cloudfront.net/video/a/b.mov"
        assert extra.container == "mov"

    async def test_details_without_files_has_no_size(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("asset_video_284392.json")
        del body["results"]["files"]
        route_asset(respx_mock, body)
        details = await provider.details(VIDEO_ID)
        assert details.renditions == ()
        assert details.clip.height is None

    async def test_details_credit_as_string(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("asset_video_284392.json")
        body["results"]["credit"] = "Robert Buchwald"
        route_asset(respx_mock, body)
        assert (await provider.details(VIDEO_ID)).clip.creator == "Robert Buchwald"

    async def test_details_credit_without_name_is_skipped(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        body = load("asset_video_284392.json")
        body["results"]["credit"] = [{"name": "", "rank": "Sgt."}, {"name": "Jane Doe", "rank": None}]
        route_asset(respx_mock, body)
        assert (await provider.details(VIDEO_ID)).clip.creator == "Jane Doe"

    @pytest.mark.parametrize(
        ("status", "body", "code"),
        [
            (403, {"errors": ["This asset is not currently published"]}, ErrorCode.CLIP_NOT_FOUND),
            (403, None, ErrorCode.CLIP_NOT_FOUND),
            (404, {"errors": ["not found"]}, ErrorCode.CLIP_NOT_FOUND),
            (403, {"errors": ["Bad Request - API key is not in a valid format"]}, ErrorCode.API_KEY_REJECTED),
            (401, {"errors": ["unauthorized"]}, ErrorCode.API_KEY_REJECTED),
            (400, {"errors": ["Invalid id"]}, ErrorCode.UPSTREAM_ERROR),
        ],
    )
    async def test_details_error_statuses(
        self, provider: Provider, respx_mock: respx.MockRouter, status: int, body: JsonValue, code: ErrorCode
    ) -> None:
        response = httpx.Response(status, json=body) if body is not None else httpx.Response(status, text="Forbidden")
        route_asset(respx_mock, response)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is code

    @pytest.mark.parametrize(
        "body",
        [
            {"results": {"id": "video:999", "type": "video", "title": "other"}},
            {"results": {"id": "video:284392", "type": "image", "title": "odd"}},
            {"results": {"title": "no id"}},
        ],
    )
    async def test_details_mismatch_is_not_found(self, provider: Provider, respx_mock: respx.MockRouter, body: JsonValue) -> None:
        route_asset(respx_mock, body)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_details_error_body_200_is_upstream_error(self, provider: Provider, respx_mock: respx.MockRouter) -> None:
        route_asset(respx_mock, load("error_400.json"))
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(VIDEO_ID)
        assert exc.value.code is ErrorCode.UPSTREAM_ERROR


# --- licence mapping -------------------------------------------------------------------------------------------


def _clip_license(record: dict[str, Any]) -> License:
    provider = DvidsProvider.__new__(DvidsProvider)
    clip = provider._clip(dvids._DvidsItem.model_validate(record), position=0)
    return clip.license


def _record(**fields: Any) -> dict[str, Any]:  # noqa: ANN401
    base: dict[str, Any] = {"id": "video:1", "type": "video", "title": "Clip", "unit_name": "1st Infantry Division"}
    return {**base, **fields}


@pytest.mark.parametrize(
    ("record", "caveat"),
    [
        (_record(short_description="Footage courtesy of Lockheed Martin."), Caveat.THIRD_PARTY_CONTENT),
        (_record(short_description="Video courtesy of Acme Films, Inc."), Caveat.THIRD_PARTY_CONTENT),
        (_record(credit=[{"name": "Boeing", "rank": ""}]), Caveat.THIRD_PARTY_CONTENT),
        (_record(credit="NASA/JPL-Caltech"), Caveat.CONTRACTOR_MADE),
        (_record(unit_name="Reuters"), Caveat.THIRD_PARTY_CONTENT),
        (_record(short_description="Courtesy video. Soldiers train."), Caveat.THIRD_PARTY_CONTENT),
        (_record(short_description="Courtesy of the U.S. Army and Acme Productions."), Caveat.THIRD_PARTY_CONTENT),
        # Allied militaries share branch words with US units but are never US government works.
        (_record(short_description="Footage courtesy of the Royal Australian Navy."), Caveat.THIRD_PARTY_CONTENT),
        (_record(short_description="Courtesy of Japan Ground Self-Defense Force."), Caveat.THIRD_PARTY_CONTENT),
        (_record(short_description="Courtesy of the U.S. Navy and British Army."), Caveat.THIRD_PARTY_CONTENT),
        (_record(unit_name="NATO Allied Air Command"), Caveat.THIRD_PARTY_CONTENT),
        (_record(credit=[{"name": "Royal Netherlands Army", "rank": ""}]), Caveat.THIRD_PARTY_CONTENT),
    ],
)
def test_third_party_evidence_downgrades(record: dict[str, Any], caveat: Caveat) -> None:
    lic = _clip_license(record)
    assert caveat in lic.caveats
    assert lic.id == licenses.GOV_HOSTED
    assert lic.commercial_use is None


@pytest.mark.parametrize(
    "text",
    [
        "Video courtesy of the U.S. Army.",
        "Footage courtesy of U.S. Navy and U.S. Marine Corps.",
        "Courtesy of the 1st Infantry Division",
        "Courtesy of NASA",
    ],
)
def test_government_courtesy_keeps_us_gov(text: str) -> None:
    lic = _clip_license(_record(short_description=text))
    assert lic.id == licenses.US_GOV_PD


@pytest.mark.parametrize("field", ["short_description", "description", "title"])
def test_copyright_notice_makes_unknown(field: str) -> None:
    lic = _clip_license(_record(**{field: "Music: Song Title © 2021 Example Records. All rights reserved."}))
    assert lic.id == licenses.UNKNOWN
    assert lic.basis is RightsBasis.UNKNOWN
    assert lic.source_statement is not None
    assert "©" in lic.source_statement


def test_foreign_unit_is_credited_in_attribution() -> None:
    lic = _clip_license(_record(unit_name="Royal Canadian Air Force"))
    assert lic.id == licenses.GOV_HOSTED
    assert "Royal Canadian Air Force" in lic.attribution_text


def test_negated_copyright_keeps_us_gov() -> None:
    lic = _clip_license(_record(short_description="This work is not protected by copyright in the United States."))
    assert lic.id == licenses.US_GOV_PD


def test_courtesy_segments_helper() -> None:
    assert dvids.courtesy_segments("B-roll. Footage courtesy of Lockheed Martin. Edited by staff.") == ["Lockheed Martin"]
    assert dvids.courtesy_segments(None) == []
    assert dvids.is_government_credit("U.S. Air Force")
    assert dvids.is_government_credit("Department of War")
    assert not dvids.is_government_credit("Acme Films")
    assert not dvids.is_government_credit("Royal Air Force")
    assert not dvids.is_government_credit("Republic of Korea Army")
    assert dvids.is_foreign_credit("Royal Air Force")
    assert not dvids.is_foreign_credit("U.S. Army Band")
    assert not dvids.is_foreign_credit(None)
    assert not dvids.is_foreign_credit("U.S. Forces Japan")
    assert not dvids.is_foreign_credit("USS Ronald Reagan (CVN 76)")


def _golden_cases() -> list[Path]:
    return sorted(GOLDENS.glob("*.json"))


def test_golden_directory_is_populated() -> None:
    assert {p.stem for p in _golden_cases()} >= {"plain_pd", "contractor_credit", "copyright_in_description"}


@pytest.mark.parametrize("path", _golden_cases(), ids=lambda p: p.stem)
def test_license_goldens(path: Path) -> None:
    case = json.loads(path.read_text(encoding="utf-8"))
    assert _clip_license(case["input"]) == License.model_validate_json(json.dumps(case["expected"]))


# --- images ----------------------------------------------------------------------------------------------------------


def _image_provider() -> DvidsProvider:
    return DvidsProvider.__new__(DvidsProvider)


def test_supports_video_and_image() -> None:
    assert DvidsProvider.info.media_types == frozenset({MediaType.VIDEO, MediaType.IMAGE})


@pytest.mark.parametrize("clip_id", ["image-366678", "284392"])
def test_clip_id_pattern_accepts_both_types(clip_id: str) -> None:
    assert validate_clip_id(DvidsProvider.info, clip_id) == clip_id


@pytest.mark.parametrize("clip_id", ["image-0", "image-", "image:1", "video-1", "graphics-1", "IMAGE-1"])
def test_clip_id_pattern_rejects(clip_id: str) -> None:
    with pytest.raises(OpenFootageError):
        validate_clip_id(DvidsProvider.info, clip_id)


class TestDvidsImages:
    pytestmark = TestDvidsContract.pytestmark

    @pytest.fixture
    def provider(self) -> DvidsProvider:
        settings = Settings(dvids_api_key=SecretStr(TEST_KEY))
        return DvidsProvider(HttpClient(create_client(settings)), settings)

    async def test_image_search_params(self, provider: DvidsProvider, respx_mock: respx.MockRouter) -> None:
        route = respx_mock.get(url__startswith=f"{API}/search").respond(200, json=load("search_empty.json"))
        filters = MetadataFilters(min_height=1080, min_duration_s=10, max_duration_s=60, orientation="portrait")
        await provider.search(search_request(filters=filters, media_type=MediaType.IMAGE))
        params = route.calls.last.request.url.params
        assert params["type"] == "image"
        assert params["aspect_ratio"] == "portrait"
        # Video-only filters never reach the image lane.
        assert "hd" not in params
        assert "from_duration" not in params
        assert "to_duration" not in params

    async def test_video_lane_passes_orientation(self, provider: DvidsProvider, respx_mock: respx.MockRouter) -> None:
        route = respx_mock.get(url__startswith=f"{API}/search").respond(200, json=load("search_empty.json"))
        await provider.search(search_request(filters=MetadataFilters(orientation="landscape")))
        assert route.calls.last.request.url.params["aspect_ratio"] == "landscape"

    async def test_image_search_maps_records(self, provider: DvidsProvider, respx_mock: respx.MockRouter) -> None:
        respx_mock.get(url__startswith=f"{API}/search").respond(200, json=load("search_images.json"))
        page = await provider.search(search_request(media_type=MediaType.IMAGE))
        assert page.native_count == len(page.clips) == 6
        assert page.total == 1000
        clips = page.clips
        assert [c.unusable_reason for c in clips] == [None] * 6
        first = clips[0]
        assert first.clip_id == "image-10163048"
        assert first.media_type is MediaType.IMAGE
        assert first.duration_s is None
        assert (first.width, first.height) == (6224, 4672)
        assert first.page_url == "https://www.dvidshub.net/image/10163048/creech-afb-hosts-farp-training-with-nellis-f-16s-and-c-130j"
        assert first.creator == "SrA Renee Blundon"
        assert first.license.id == licenses.US_GOV_PD
        assert first.license.confidence is Confidence.INFERRED
        assert first.license.source_statement == dvids.DOW_STATEMENT
        # Contractor credit and an allied navy downgrade; a copyright notice makes the licence unknown.
        contractor, allied, notice = clips[2].license, clips[3].license, clips[4].license
        assert Caveat.CONTRACTOR_MADE in contractor.caveats or Caveat.THIRD_PARTY_CONTENT in contractor.caveats
        assert contractor.commercial_use is None
        assert contractor.id != licenses.US_GOV_PD
        assert Caveat.THIRD_PARTY_CONTENT in allied.caveats
        assert allied.commercial_use is None
        assert notice.id == licenses.UNKNOWN
        assert clips[5].page_url.startswith("https://www.dvidshub.net/image/900204/")

    async def test_other_types_in_the_image_lane_are_unusable(self, provider: DvidsProvider, respx_mock: respx.MockRouter) -> None:
        results = [
            {"id": "video:638996", "type": "video", "title": "Disney and Veterans"},
            {"id": "graphics:900205", "type": "graphics", "title": "Infographic"},
            {"id": "image:900206", "type": "video", "title": "Mislabelled"},
        ]
        respx_mock.get(url__startswith=f"{API}/search").respond(200, json={"page_info": {"total_results": 3}, "results": results})
        page = await provider.search(search_request(media_type=MediaType.IMAGE))
        assert [c.unusable_reason for c in page.clips] == ["not an image (video)", "not an image (graphics)", "not an image (video)"]

    async def test_image_details(self, provider: DvidsProvider, respx_mock: respx.MockRouter) -> None:
        route = route_asset(respx_mock, load("asset_image_366678.json"))
        details = await provider.details(IMAGE_ID)
        assert route.calls.last.request.url.params["id"] == "image:366678"
        clip = details.clip
        assert clip.clip_id == IMAGE_ID
        assert clip.media_type is MediaType.IMAGE
        assert clip.duration_s is None
        assert (clip.width, clip.height) == (4080, 2720)
        assert clip.title == "Tanks"
        assert clip.creator == "Master Sgt. Christopher Matt"
        assert clip.date == "2011-01-30"
        assert clip.page_url == "https://www.dvidshub.net/image/366678/tanks"
        assert clip.license.id == licenses.US_GOV_PD
        (rendition,) = details.renditions
        assert (rendition.id, rendition.container, rendition.width, rendition.height) == ("original", "jpg", 4080, 2720)
        assert rendition.url == "https://d34w7g4gy10iej.cloudfront.net/photos/1102/366678.jpg"
        target = await provider.resolve_download(IMAGE_ID, "best")
        assert target.suggested_ext == "jpg"

    @pytest.mark.parametrize(
        ("change", "renditions"),
        [
            ({"image": "http://d34w7g4gy10iej.cloudfront.net/photos/1102/366678.png"}, 1),  # upgraded to https
            ({"image": "https://evil.cloudfront.net/photos/1102/366678.jpg"}, 0),
            ({"image": "https://d34w7g4gy10iej.cloudfront.net/photos/1102/366678"}, 0),  # no file type
            ({"image": None}, 0),
            ({"dimensions": None}, 1),
            ({"dimensions": {"width": "", "height": "0"}}, 1),
        ],
    )
    async def test_image_rendition_edges(
        self, provider: DvidsProvider, respx_mock: respx.MockRouter, change: dict[str, Any], renditions: int
    ) -> None:
        body = load("asset_image_366678.json")
        body["results"].update(change)
        route_asset(respx_mock, body)
        details = await provider.details(IMAGE_ID)
        assert len(details.renditions) == renditions
        assert (details.clip.unusable_reason is None) is (renditions == 1)
        if not renditions:
            assert details.clip.unusable_reason == "no image file on an allowlisted host"

    async def test_image_details_wrong_asset(self, provider: DvidsProvider, respx_mock: respx.MockRouter) -> None:
        body = load("asset_image_366678.json")
        body["results"]["id"] = "video:366678"
        route_asset(respx_mock, body)
        with pytest.raises(OpenFootageError) as exc:
            await provider.details(IMAGE_ID)
        assert exc.value.code is ErrorCode.CLIP_NOT_FOUND

    async def test_video_ids_stay_numeric(self, provider: DvidsProvider, respx_mock: respx.MockRouter) -> None:
        route = route_asset(respx_mock)
        details = await provider.details(VIDEO_ID)
        assert route.calls.last.request.url.params["id"] == f"video:{VIDEO_ID}"
        assert details.clip.media_type is MediaType.VIDEO


def test_image_license_golden() -> None:
    case = json.loads((GOLDENS / "image_plain_pd.json").read_text(encoding="utf-8"))
    clip = _image_provider()._clip(dvids._DvidsItem.model_validate(case["input"]), position=0)
    assert clip.media_type is MediaType.IMAGE
    assert clip.license == License.model_validate_json(json.dumps(case["expected"]))
