"""Live check against the real Smithsonian Open Access API (deselected by default; run with ``make live``).

Needs ``OPENFOOTAGE_SMITHSONIAN_API_KEY`` (an api.data.gov key); skips without it. ``DEMO_KEY`` is never a default.
"""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.smithsonian import KEY_ENV, SmithsonianProvider

pytestmark = pytest.mark.live


async def test_live_search_and_details() -> None:
    settings = Settings()
    if settings.api_key(KEY_ENV) is None:
        pytest.skip("OPENFOOTAGE_SMITHSONIAN_API_KEY is not set")
    async with create_client(settings) as client:
        provider = SmithsonianProvider(HttpClient(client), settings)
        request = ProviderSearch(
            query="locomotive", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
        )
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert any(clip.license.id == "CC0-1.0" for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://ids.si.edu/") for r in details.renditions)
