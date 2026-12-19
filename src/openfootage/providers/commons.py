"""Wikimedia Commons provider. Registered as a stub until its implementation lands."""

from typing import ClassVar, Final

from openfootage.config import Settings
from openfootage.http import HttpClient
from openfootage.models import ClipDetails
from openfootage.providers.base import PROTOCOL_VERSION, DownloadTarget, Paging, ProviderInfo, ProviderPage, ProviderSearch

IMPLEMENTED: Final = False


class CommonsProvider:
    info: ClassVar[ProviderInfo] = ProviderInfo(
        id="commons",
        name="Wikimedia Commons",
        homepage="https://commons.wikimedia.org",
        terms_url="https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia",
        license_summary="Per-file Creative Commons licenses and public-domain tags, reviewed by the community",
        protocol_version=PROTOCOL_VERSION,
        default_enabled=True,
        paging=Paging.OFFSET,
        max_page_size=50,
        max_offset=10_000,
        max_concurrency=2,
        min_interval_s=0.2,
        timeout_s=None,
        download_host_suffixes=("upload.wikimedia.org",),
        clip_id_pattern=r"[^#<>\[\]|{}/:\\\x00-\x1f]{1,240}",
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
