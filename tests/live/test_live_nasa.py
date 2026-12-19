"""Live check against the real NASA Image and Video Library API (deselected by default; run with ``make live``)."""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.nasa import NasaProvider

pytestmark = pytest.mark.live


async def test_live_search_and_details() -> None:
    settings = Settings()
    async with create_client(settings) as client:
        provider = NasaProvider(HttpClient(client), settings)
        request = ProviderSearch(query="apollo 11", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        page = await provider.search(request)
        assert page.clips
        assert all(clip.license.attribution_text for clip in page.clips)
        details = await provider.details(page.clips[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://images-assets.nasa.gov/") for r in details.renditions)
