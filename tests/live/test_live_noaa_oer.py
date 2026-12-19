"""Live check against the real NOAA OneStop API (deselected by default; run with ``make live``). Keyless."""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.noaa_oer import NoaaOerProvider

pytestmark = pytest.mark.live


async def test_live_search_and_details() -> None:
    settings = Settings()
    async with create_client(settings) as client:
        provider = NoaaOerProvider(HttpClient(client), settings)
        request = ProviderSearch(query="octopus", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        page = await provider.search(request)
        assert page.clips
        assert page.total
        assert all(clip.license.attribution_text for clip in page.clips)
        usable = next(clip for clip in page.clips if clip.unusable_reason is None)
        details = await provider.details(usable.clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://") and r.height == 360 for r in details.renditions)
