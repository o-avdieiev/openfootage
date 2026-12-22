"""Live check against the real DVIDS API (deselected by default; run with ``make live``). Skips without a key."""

import time

import httpx
import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client, host_allowed
from openfootage.models import MediaType
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.dvids import DvidsProvider

pytestmark = pytest.mark.live


async def test_live_search_and_details() -> None:
    settings = Settings()
    if settings.api_key("OPENFOOTAGE_DVIDS_API_KEY") is None:
        pytest.skip("OPENFOOTAGE_DVIDS_API_KEY is not set")
    async with create_client(settings) as client:
        provider = DvidsProvider(HttpClient(client), settings)
        request = ProviderSearch(query="c-17 takeoff", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert all(clip.license.attribution_text for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.renditions
        for rendition in details.renditions:
            assert rendition.url.startswith("https://")
            assert host_allowed(httpx.URL(rendition.url), provider.info.download_host_suffixes)


async def test_live_image_search_and_details() -> None:
    settings = Settings()
    if settings.api_key("OPENFOOTAGE_DVIDS_API_KEY") is None:
        pytest.skip("OPENFOOTAGE_DVIDS_API_KEY is not set")
    async with create_client(settings) as client:
        provider = DvidsProvider(HttpClient(client), settings)
        request = ProviderSearch(
            query="c-17", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
        )
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert all(clip.media_type is MediaType.IMAGE and clip.clip_id.startswith("image-") for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.clip.media_type is MediaType.IMAGE
        assert details.renditions, "the image file is not on the allowlisted CDN host"
        for rendition in details.renditions:
            assert host_allowed(httpx.URL(rendition.url), provider.info.download_host_suffixes)
