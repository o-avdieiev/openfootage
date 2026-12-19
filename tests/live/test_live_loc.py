"""Live check of the Library of Congress provider against loc.gov (run with ``-m live``)."""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.loc import LocProvider

pytestmark = pytest.mark.live

# A short 1898 Edison actuality from the Paper Print collection with downloadable files.
KNOWN_FILM = "00694211"


async def test_live_loc_search_and_details() -> None:
    settings = Settings()
    async with create_client(settings) as client:
        provider = LocProvider(HttpClient(client), settings)
        request = ProviderSearch(query="edison train", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        page = await provider.search(request)
        assert page.clips
        assert all(clip.license.attribution_text for clip in page.clips)

        details = await provider.details(KNOWN_FILM)
        assert details.renditions
        assert all(r.url.startswith("https://tile.loc.gov/") for r in details.renditions)
