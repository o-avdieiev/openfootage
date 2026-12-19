"""Built-in providers. Adding a source means one module here and one line in ``BUILTIN_PROVIDERS``."""

from typing import Final

from openfootage.providers.base import ProviderFactory
from openfootage.providers.commons import CommonsProvider
from openfootage.providers.internet_archive import InternetArchiveProvider
from openfootage.providers.loc import LocProvider
from openfootage.providers.nasa import NasaProvider
from openfootage.providers.noaa_oer import NoaaOerProvider

BUILTIN_PROVIDERS: Final[tuple[ProviderFactory, ...]] = (
    NasaProvider,
    CommonsProvider,
    InternetArchiveProvider,
    LocProvider,
    NoaaOerProvider,
)

__all__ = ["BUILTIN_PROVIDERS"]
