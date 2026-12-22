"""Live check against the real National Archives Catalog API v2 (deselected by default; run with ``make live``).

Needs ``OPENFOOTAGE_NARA_API_KEY``; skipped without it. Each run spends four of the key's 10,000 monthly queries.
"""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.nara import ENV_VAR, NaraProvider

pytestmark = pytest.mark.live


async def test_live_search_and_details() -> None:
    settings = Settings()
    if not settings.api_key(ENV_VAR):
        pytest.skip(f"{ENV_VAR} is not set")
    async with create_client(settings) as client:
        provider = NaraProvider(HttpClient(client), settings)
        request = ProviderSearch(query="apollo 11", offset=0, size=20, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        page = await provider.search(request)
        assert page.clips
        assert all(clip.license.attribution_text for clip in page.clips)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable, "no search hit has an online video on an allowlisted host"
        details = await provider.details(usable[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://nara-media-001.s3.amazonaws.com/") for r in details.renditions)


async def test_live_image_search_and_details() -> None:
    settings = Settings()
    if not settings.api_key(ENV_VAR):
        pytest.skip(f"{ENV_VAR} is not set")
    async with create_client(settings) as client:
        provider = NaraProvider(HttpClient(client), settings)
        request = ProviderSearch(
            query="apollo 11", offset=0, size=20, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
        )
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable, "no photograph hit has an online image on an allowlisted host"
        assert all(clip.media_type is MediaType.IMAGE for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.clip.media_type is MediaType.IMAGE
        assert details.renditions
        assert all(r.url.startswith("https://nara-media-001.s3.amazonaws.com/") for r in details.renditions)
