"""Live check of the Europeana provider (run with ``-m live``; needs ``OPENFOOTAGE_EUROPEANA_API_KEY``)."""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.europeana import ENV_VAR, EuropeanaProvider

pytestmark = pytest.mark.live

# Polygoon newsreel item on Openbeelden (CC BY-SA 4.0, direct MP4 on www.openbeelden.nl).
KNOWN_RECORD = "2051906~data_euscreenXL_https___www_openbeelden_nl_media_80868"


async def test_live_europeana_search_and_details() -> None:
    settings = Settings()
    if settings.api_key(ENV_VAR) is None:
        pytest.skip(f"{ENV_VAR} is not set")
    async with create_client(settings) as client:
        provider = EuropeanaProvider(HttpClient(client), settings)
        request = ProviderSearch(query="windmill", offset=0, size=10, filters=MetadataFilters(), deadline=time.monotonic() + 60)
        page = await provider.search(request)
        assert page.clips
        assert any(clip.unusable_reason is None and clip.license.commercial_use for clip in page.clips)

        details = await provider.details(KNOWN_RECORD)
        assert details.renditions
        assert all(r.url.startswith("https://www.openbeelden.nl/") for r in details.renditions)
        assert details.clip.license.id == "CC-BY-SA-4.0"


async def test_live_europeana_image_search_and_details() -> None:
    settings = Settings()
    if settings.api_key(ENV_VAR) is None:
        pytest.skip(f"{ENV_VAR} is not set")
    async with create_client(settings) as client:
        provider = EuropeanaProvider(HttpClient(client), settings)
        request = ProviderSearch(
            query="lighthouse", offset=0, size=30, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
        )
        page = await provider.search(request)
        usable = [c for c in page.clips if c.unusable_reason is None]
        assert usable
        assert all(c.media_type is MediaType.IMAGE for c in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.clip.media_type is MediaType.IMAGE
        assert details.renditions
        assert all(r.url.startswith("https://") for r in details.renditions)
