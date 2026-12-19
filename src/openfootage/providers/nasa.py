"""NASA Image and Video Library provider. Registered as a stub until its implementation lands."""

from typing import ClassVar, Final

from openfootage.config import Settings
from openfootage.http import HttpClient
from openfootage.models import ClipDetails
from openfootage.providers.base import PROTOCOL_VERSION, DownloadTarget, Paging, ProviderInfo, ProviderPage, ProviderSearch

IMPLEMENTED: Final = False


class NasaProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="nasa",
        name="NASA Image and Video Library",
        homepage="https://images.nasa.gov",
        terms_url="https://www.nasa.gov/nasa-brand-center/images-and-media/",
        license_summary="US government works, public domain in the US; NASA insignia, endorsement and likeness restrictions apply",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.PAGE,
        max_page_size=100,
        max_offset=10_000,
        max_concurrency=2,
        min_interval_s=0.0,
        timeout_s=None,
        download_host_suffixes=("images-assets.nasa.gov",),
        clip_id_pattern=r"[^/\\?#%\x00-\x1f]{1,200}",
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
