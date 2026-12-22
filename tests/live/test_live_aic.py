"""Live check against the real Art Institute of Chicago API (deselected by default; run with ``make live``)."""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client, user_agent
from openfootage.models import MediaType
from openfootage.providers.aic import AicProvider
from openfootage.providers.base import MetadataFilters, ProviderSearch

pytestmark = pytest.mark.live

JPEG_MAGIC = b"\xff\xd8\xff"


async def test_live_search_details_and_smallest_download() -> None:
    settings = Settings()
    async with create_client(settings) as client:
        http = HttpClient(client)
        provider = AicProvider(http, settings)
        request = ProviderSearch(
            query="cats", offset=0, size=5, filters=MetadataFilters(), deadline=time.monotonic() + 60, media_type=MediaType.IMAGE
        )
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert all(clip.media_type is MediaType.IMAGE and clip.license.attribution_text for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://www.artic.edu/iiif/2/") for r in details.renditions)
        target = await provider.resolve_download(usable[0].clip_id, "smallest")
        # AIC's CDN challenges image requests without the AIC-User-Agent header (seen live 2026-12-21), and the core
        # downloader cannot send provider headers yet, so this check fetches the rendition with the header itself.
        response = await client.get(target.url, headers={"AIC-User-Agent": user_agent(settings)})
        assert response.status_code == 200
        assert response.content.startswith(JPEG_MAGIC)
