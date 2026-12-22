"""Live check against the real NASA Image and Video Library API (deselected by default; run with ``make live``)."""

import time
from pathlib import Path

import pytest

from openfootage.config import Settings
from openfootage.download import download
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType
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


async def test_live_image_search_details_and_download(tmp_path: Path) -> None:
    settings = Settings()
    async with create_client(settings) as client:
        http = HttpClient(client)
        provider = NasaProvider(http, settings)
        request = ProviderSearch(
            query="apollo 11", offset=0, size=3, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
        )
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert all(clip.media_type is MediaType.IMAGE and clip.license.attribution_text for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.clip.media_type is MediaType.IMAGE
        assert details.renditions
        assert all(r.url.startswith("https://images-assets.nasa.gov/image/") for r in details.renditions)
        target = await provider.resolve_download(details.clip.clip_id, "smallest")
        result = await download(http, provider, details.clip, target, root=tmp_path, max_bytes=settings.max_image_bytes)
        assert Path(result.path).stat().st_size > 0
