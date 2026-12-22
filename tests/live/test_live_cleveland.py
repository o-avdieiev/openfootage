"""Live check against the real Cleveland Museum of Art Open Access API (deselected by default; run with ``make live``)."""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.cleveland import ClevelandProvider

pytestmark = pytest.mark.live

JPEG_MAGIC = b"\xff\xd8\xff"


async def test_live_search_details_and_smallest_download() -> None:
    settings = Settings()
    async with create_client(settings) as client:
        http = HttpClient(client)
        provider = ClevelandProvider(http, settings)
        request = ProviderSearch(
            query="cats", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
        )
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert all(clip.media_type is MediaType.IMAGE and clip.license.attribution_text for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://openaccess-cdn.clevelandart.org/") for r in details.renditions)
        target = await provider.resolve_download(usable[0].clip_id, "smallest")
        politeness = provider.info.politeness(settings)
        async with http.stream_download(
            provider.info.id, politeness, target.url, allowed_suffixes=provider.info.download_host_suffixes
        ) as response:
            head = b""
            async for chunk in response.aiter_bytes():
                head += chunk
                if len(head) >= len(JPEG_MAGIC):
                    break
        assert head.startswith(JPEG_MAGIC)
