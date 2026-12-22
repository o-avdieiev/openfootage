"""Live check against the real Art Institute of Chicago API (deselected by default; run with ``make live``)."""

import time
from pathlib import Path

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType
from openfootage.providers.aic import AicProvider
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.registry import Registry
from openfootage.service import FootageService

pytestmark = pytest.mark.live

JPEG_MAGIC = b"\xff\xd8\xff"


async def test_live_search_details_and_smallest_download(tmp_path: Path) -> None:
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
        # Through the real downloader: AIC's image server refuses requests without the provider's AIC-User-Agent header.
        service = FootageService(Registry.load(http, settings, builtins=(AicProvider,), entry_points=lambda: ()), http, settings)
        result = await service.download("aic", usable[0].clip_id, "smallest", download_dir=tmp_path)
        assert Path(result.path).read_bytes().startswith(JPEG_MAGIC)
        assert result.license.id == "CC0-1.0"
