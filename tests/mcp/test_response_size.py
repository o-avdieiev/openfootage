import json

import pytest

from mcp import Client
from openfootage import licenses
from openfootage.licenses import AttributionParts
from openfootage.models import Caveat, Confidence, LicenseSummary, MediaType, Origin, RightsBasis, SearchHit, SearchQuery, SearchResult
from openfootage.service import FootageService
from tests.mcp.support import make_server

LIMIT_BYTES = 8 * 1024
# A real next_cursor over three sources, as FootageService encodes it.
CURSOR = (
    "eyJ2IjoxLCJxaCI6IjkwYjRlZmZmZWIxYWJkNjEiLCJwIjp7ImNvbW1vbnMiOnsib2ZmIjo0LCJkb25lIjpmYWxzZSwiZmFpbHMiOjAsIm5hdGl2ZSI6bnVsbH0s"
    "ImludGVybmV0X2FyY2hpdmUiOnsib2ZmIjozLCJkb25lIjpmYWxzZSwiZmFpbHMiOjAsIm5hdGl2ZSI6bnVsbH0sIm5hc2EiOnsib2ZmIjozLCJkb25lIjpmYWxzZSwi"
    "ZmFpbHMiOjAsIm5hdGl2ZSI6bnVsbH19fQ"
)


def realistic_hit(index: int, title_len: int) -> SearchHit:
    clip_id = f"KSC-20210730-MH-JBS01-{index:04d}"
    title = (f"Hit {index:02d} " + "Perseverance rover and Ingenuity helicopter first flight on Mars, Jezero crater " * 2)[:title_len]
    page_url = f"https://images.nasa.gov/details/{clip_id}"
    parts = AttributionParts(title=title, author="NASA/JPL-Caltech/ASU/MSSS", source_name="NASA Image and Video Library", page_url=page_url)
    # Worst case for the compact view: a NASA JPL item carries four caveats.
    caveats = (Caveat.CONTRACTOR_MADE, Caveat.NO_ENDORSEMENT, Caveat.PUBLICITY_LIKENESS, Caveat.TRADEMARK_INSIGNIA)
    lic = licenses.build_license(
        license_id=licenses.NASA_MEDIA_GUIDELINES,
        basis=RightsBasis.AGENCY_POLICY,
        confidence=Confidence.SOURCE_DEFAULT,
        parts=parts,
        caveats=caveats,
    )
    assert len(title) == title_len
    return SearchHit(
        source="nasa",
        clip_id=clip_id,
        media_type=MediaType.VIDEO,
        title=title,
        duration_s=2902.0,
        width=1920,
        height=1080,
        license=LicenseSummary(id=lic.id, commercial_use=lic.commercial_use, confidence=lic.confidence, caveats=tuple(sorted(lic.caveats))),
        page_url=page_url,
        thumbnail_url=f"https://images-assets.nasa.gov/video/{clip_id}/{clip_id}~thumb.jpg",
        origin=Origin.BUILTIN,
    )


async def structured_size(monkeypatch: pytest.MonkeyPatch, title_len: int) -> int:
    async def fake_search(self: FootageService, q: SearchQuery) -> SearchResult:
        return SearchResult(hits=tuple(realistic_hit(i, title_len) for i in range(q.limit)), next_cursor=CURSOR)

    monkeypatch.setattr(FootageService, "search", fake_search)
    async with Client(make_server()) as client:
        result = await client.call_tool("search_footage", {"query": "ingenuity"})
    assert not result.is_error
    assert result.structured_content is not None
    assert len(result.structured_content["hits"]) == 10
    return len(json.dumps(result.structured_content, separators=(",", ":"), ensure_ascii=False).encode())


async def test_ten_hits_with_max_length_titles_fit_in_eight_kilobytes(monkeypatch: pytest.MonkeyPatch) -> None:
    size = await structured_size(monkeypatch, 120)
    assert size <= LIMIT_BYTES, size


async def test_ten_hits_with_typical_titles_fit_in_eight_kilobytes(monkeypatch: pytest.MonkeyPatch) -> None:
    size = await structured_size(monkeypatch, 60)
    assert size <= LIMIT_BYTES, size
