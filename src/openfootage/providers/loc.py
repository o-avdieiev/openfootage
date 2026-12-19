"""Library of Congress provider. Registered as a stub until its implementation lands."""

from typing import ClassVar, Final

from openfootage.config import Settings
from openfootage.http import HttpClient
from openfootage.models import ClipDetails
from openfootage.providers.base import PROTOCOL_VERSION, DownloadTarget, Paging, ProviderInfo, ProviderPage, ProviderSearch

IMPLEMENTED: Final = False


class LocProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="loc",
        name="Library of Congress",
        homepage="https://www.loc.gov",
        terms_url="https://www.loc.gov/legal/",
        license_summary="Film and video collections; rights are stated per item and are unknown in search results",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=False,
        paging=Paging.PAGE,
        max_page_size=100,
        max_offset=None,
        max_concurrency=1,
        min_interval_s=1.0,
        timeout_s=10.0,
        download_host_suffixes=("tile.loc.gov", "cdn.loc.gov"),
        clip_id_pattern=r"[a-z0-9][a-z0-9._-]{0,63}",
    )

    def __init__(self, http: HttpClient, settings: Settings) -> None:
        self._http = http
        self._settings = settings

    async def search(self, request: ProviderSearch) -> ProviderPage:
        raise NotImplementedError

    async def details(self, clip_id: str) -> ClipDetails:
        raise NotImplementedError

    async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
        raise NotImplementedError
