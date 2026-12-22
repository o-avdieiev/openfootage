"""Live check against the real Openverse API (deselected by default; run with ``make live``; skips without a client).

Anonymous clients get only 10 searches a day, so this test needs the registered client's id and secret.
"""

import time

import pytest

from openfootage.config import Settings
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType
from openfootage.providers.base import MetadataFilters, ProviderSearch
from openfootage.providers.openverse import CLIENT_ID_ENV, CLIENT_SECRET_ENV, OpenverseProvider

pytestmark = pytest.mark.live


async def test_live_search_and_details() -> None:
    settings = Settings()
    if settings.api_key(CLIENT_ID_ENV) is None or settings.api_key(CLIENT_SECRET_ENV) is None:
        pytest.skip("OPENFOOTAGE_OPENVERSE_CLIENT_ID / OPENFOOTAGE_OPENVERSE_CLIENT_SECRET are not set")
    async with create_client(settings) as client:
        http = HttpClient(client)
        provider = OpenverseProvider(http, settings)
        request = ProviderSearch(
            query="locomotive",
            offset=0,
            size=10,
            filters=MetadataFilters(),
            deadline=time.monotonic() + 60,
            media_type=MediaType.IMAGE,
        )
        page = await provider.search(request)
        usable = [clip for clip in page.clips if clip.unusable_reason is None]
        assert usable
        assert all(clip.license.attribution_text for clip in usable)
        details = await provider.details(usable[0].clip_id)
        assert details.renditions
        assert all(r.url.startswith("https://") for r in details.renditions)
