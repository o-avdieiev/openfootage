"""openfootage: search openly licensed and public-domain video footage with license-aware results."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("openfootage")
except PackageNotFoundError:  # pragma: no cover - only when running from an uninstalled source tree
    __version__ = "0.1.0"

__all__ = ["__version__"]
