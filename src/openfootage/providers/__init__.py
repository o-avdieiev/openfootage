"""Built-in providers. Adding a source means one module here and one line in ``BUILTIN_PROVIDERS``."""

from typing import Final

from openfootage.providers.base import ProviderFactory
from openfootage.providers.commons import CommonsProvider
from openfootage.providers.europeana import EuropeanaProvider
from openfootage.providers.dvids import DvidsProvider
from openfootage.providers.internet_archive import InternetArchiveProvider
from openfootage.providers.loc import LocProvider
from openfootage.providers.nara import NaraProvider
from openfootage.providers.nasa import NasaProvider
from openfootage.providers.noaa_oer import NoaaOerProvider
from openfootage.providers.pexels import PexelsProvider
from openfootage.providers.pixabay import PixabayProvider

BUILTIN_PROVIDERS: Final[tuple[ProviderFactory, ...]] = (
    NasaProvider,
    CommonsProvider,
    InternetArchiveProvider,
    LocProvider,
    PexelsProvider,
    PixabayProvider,
    NoaaOerProvider,
    EuropeanaProvider,
)
BUILTIN_PROVIDERS: Final[tuple[ProviderFactory, ...]] = (NasaProvider, CommonsProvider, InternetArchiveProvider, LocProvider, NaraProvider)
    DvidsProvider,
)

__all__ = ["BUILTIN_PROVIDERS"]
