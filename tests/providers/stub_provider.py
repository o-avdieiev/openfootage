"""Synthetic not-yet-implemented providers for registry and service tests.

The registry treats a provider as a stub when its class's module sets ``IMPLEMENTED = False`` (the convention built-in
stubs follow until their implementation lands). Classes built here live in this module, so they are always stubs,
whatever the implementation status of the real built-in providers.
"""

from typing import ClassVar, Final

from openfootage.config import Settings
from openfootage.http import HttpClient
from openfootage.models import ClipDetails
from openfootage.providers.base import (
    PROTOCOL_VERSION,
    DownloadTarget,
    Paging,
    ProviderFactory,
    ProviderInfo,
    ProviderPage,
    ProviderSearch,
)

IMPLEMENTED: Final = False


class StubCalledError(AssertionError):
    """Raised if a stub provider is ever asked to do work."""


def make_stub_provider(source_id: str, *, default_enabled: bool = True) -> ProviderFactory:
    """Build a stub provider class that fails loudly if any of its methods are called."""

    class StubProvider:
        info: ClassVar[ProviderInfo] = ProviderInfo(
            id=source_id,
            name=f"Stub {source_id}",
            homepage="https://stub.example",
            terms_url="https://stub.example/terms",
            license_summary="Stub test provider",
            protocol_version=PROTOCOL_VERSION,
            default_enabled=default_enabled,
            paging=Paging.OFFSET,
            max_page_size=50,
            max_offset=10_000,
            download_host_suffixes=("media.stub.example",),
            clip_id_pattern=r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}",
        )

        def __init__(self, http: HttpClient, settings: Settings) -> None:
            pass

        async def search(self, request: ProviderSearch) -> ProviderPage:
            raise StubCalledError(f"stub {source_id} was searched")

        async def details(self, clip_id: str) -> ClipDetails:
            raise StubCalledError(f"stub {source_id} details were requested")

        async def resolve_download(self, clip_id: str, rendition: str) -> DownloadTarget:
            raise StubCalledError(f"stub {source_id} download was resolved")

    StubProvider.__name__ = f"StubProvider_{source_id}"
    return StubProvider
