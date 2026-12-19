"""Live check against the real Wikimedia Commons API (deselected by default; run with ``make live``)."""

import time

import pytest

from openfootage.cache import TTLCache
from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.commons import CommonsProvider

pytestmark = pytest.mark.live


async def test_live_commons_search_and_details() -> None:
    settings = Settings()
    cache: TTLCache[str, bytes] = TTLCache(ttl_s=60, max_bytes=8 * 1024**2, size_of=len)
    request = ProviderSearch(query="apollo 11", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 30)
    async with create_client(settings) as client:
        provider = CommonsProvider(HttpClient(client, cache=cache), settings)
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert any(clip.license.basis != "unknown" for clip in usable)
        details = await provider.details(usable[0].clip_id)
    assert details.renditions
    assert details.renditions[0].url.startswith("https://upload.wikimedia.org/")
