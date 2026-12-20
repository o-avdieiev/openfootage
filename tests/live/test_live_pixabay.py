"""Live check against the real Pixabay videos and images APIs (deselected by default; run with ``make live``).

Needs ``OPENFOOTAGE_PIXABAY_API_KEY``; skips without it. About four API requests and one small image download.
"""

import time
from pathlib import Path

import pytest

from openfootage.config import Settings
from openfootage.download import download
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.pixabay import PixabayProvider

pytestmark = pytest.mark.live


def _settings() -> Settings:
    settings = Settings()
    if settings.api_key("OPENFOOTAGE_PIXABAY_API_KEY") is None:
        pytest.skip("OPENFOOTAGE_PIXABAY_API_KEY is not set")
    return settings


async def test_live_search_and_details() -> None:
    settings = _settings()
    async with create_client(settings) as client:
        provider = PixabayProvider(HttpClient(client), settings)
        request = ProviderSearch(query="ocean waves", offset=0, size=3, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        page = await provider.search(request)
        assert page.clips
        assert all(clip.license.attribution_text for clip in page.clips)
        details = await provider.details(page.clips[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://cdn.pixabay.com/") for r in details.renditions)


async def test_live_image_search_details_and_download(tmp_path: Path) -> None:
    settings = _settings()
    async with create_client(settings) as client:
        http = HttpClient(client)
        provider = PixabayProvider(http, settings)
        request = ProviderSearch(
            query="lighthouse",
            offset=0,
            size=3,
            filters=MetadataFilters(orientation="landscape"),
            deadline=time.monotonic() + 60,
            media_type=MediaType.IMAGE,
        )
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert all(clip.media_type is MediaType.IMAGE and clip.clip_id.startswith("image-") for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.clip.media_type is MediaType.IMAGE
        assert {r.id for r in details.renditions} == {"large", "web"}
        assert all(r.url.startswith("https://pixabay.com/get/") for r in details.renditions)
        target = await provider.resolve_download(details.clip.clip_id, "smallest")
        result = await download(http, provider, details.clip, target, root=tmp_path, max_bytes=settings.max_image_bytes)
        assert result.bytes > 0
        assert Path(result.path).suffix in (".jpg", ".png")
