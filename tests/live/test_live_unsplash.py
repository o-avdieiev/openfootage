"""Live check against the real Unsplash API (deselected by default; run with ``make live``; skips without a key).

A download resolution triggers the photo's tracking endpoint, which counts toward the hourly quota.
"""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.unsplash import KEY_ENV, UnsplashProvider

pytestmark = pytest.mark.live


async def test_live_search_details_and_download_target() -> None:
    settings = Settings()
    if settings.api_key(KEY_ENV) is None:
        pytest.skip("OPENFOOTAGE_UNSPLASH_API_KEY is not set")
    async with create_client(settings) as client:
        provider = UnsplashProvider(HttpClient(client), settings)
        request = ProviderSearch(
            query="locomotive", offset=0, size=3, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
        )
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert all(clip.license.attribution_text for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://images.unsplash.com/") for r in details.renditions)
        target = await provider.resolve_download(usable[0].clip_id, "w1920")
        assert "ixid=" in target.url
