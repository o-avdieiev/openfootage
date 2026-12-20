"""Live check against the real Pixabay videos API (deselected by default; run with ``make live``).

Needs ``OPENFOOTAGE_PIXABAY_API_KEY``; skips without it.
"""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.pixabay import PixabayProvider

pytestmark = pytest.mark.live


async def test_live_search_and_details() -> None:
    settings = Settings()
    if settings.api_key("OPENFOOTAGE_PIXABAY_API_KEY") is None:
        pytest.skip("OPENFOOTAGE_PIXABAY_API_KEY is not set")
    async with create_client(settings) as client:
        provider = PixabayProvider(HttpClient(client), settings)
        request = ProviderSearch(query="ocean waves", offset=0, size=3, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        page = await provider.search(request)
        assert page.clips
        assert all(clip.license.attribution_text for clip in page.clips)
        details = await provider.details(page.clips[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://cdn.pixabay.com/") for r in details.renditions)
