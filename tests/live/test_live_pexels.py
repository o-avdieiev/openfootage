"""Live check against the real Pexels API (deselected by default; run with ``make live``; skips without a key)."""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.pexels import PexelsProvider

pytestmark = pytest.mark.live


async def test_live_search_and_details() -> None:
    settings = Settings()
    if settings.api_key(PexelsProvider.info.requires_key or "") is None:
        pytest.skip("OPENFOOTAGE_PEXELS_API_KEY is not set")
    async with create_client(settings) as client:
        provider = PexelsProvider(HttpClient(client), settings)
        request = ProviderSearch(query="forest", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        page = await provider.search(request)
        assert page.clips
        assert all(clip.license.attribution_text for clip in page.clips)
        details = await provider.details(page.clips[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://videos.pexels.com/") for r in details.renditions)


async def test_live_photo_search_and_details() -> None:
    settings = Settings()
    if settings.api_key(PexelsProvider.info.requires_key or "") is None:
        pytest.skip("OPENFOOTAGE_PEXELS_API_KEY is not set")
    async with create_client(settings) as client:
        provider = PexelsProvider(HttpClient(client), settings)
        request = ProviderSearch(
            query="lighthouse", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
        )
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert all(clip.media_type is MediaType.IMAGE and clip.clip_id.startswith("photo-") for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://images.pexels.com/") for r in details.renditions)
