"""Internet Archive provider. Registered as a stub until its implementation lands."""

from typing import ClassVar, Final

from openfootage.config import Settings
from openfootage.http import HttpClient
from openfootage.models import ClipDetails
from openfootage.providers.base import PROTOCOL_VERSION, DownloadTarget, Paging, ProviderInfo, ProviderPage, ProviderSearch

IMPLEMENTED: Final = False


class InternetArchiveProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="internet_archive",
        name="Internet Archive",
        homepage="https://archive.org",
        terms_url="https://archive.org/about/terms.php",
        license_summary="Selected film collections (Prelinger, FedFlix, US government films, NASA); rights are as asserted by uploaders",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=100,
        max_offset=10_000,
        max_concurrency=2,
        min_interval_s=0.5,
        timeout_s=None,
        download_host_suffixes=("archive.org",),
        clip_id_pattern=r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}",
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
