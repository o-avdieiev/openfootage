"""Built-in providers, discovered: every module in this package (except ``base`` and ``_*``) exports its factory as
``PROVIDER: Final[ProviderFactory]``. Adding a source means adding one module; no shared file changes.
"""

import importlib
import pkgutil
from typing import Final

from openfootage.providers.base import ProviderFactory, ProviderInfo

_NOT_PROVIDERS: Final = frozenset({"base"})


def builtin_module_names() -> tuple[str, ...]:
    """Sorted names of the provider modules in this package."""
    return tuple(sorted(m.name for m in pkgutil.iter_modules(__path__) if not m.name.startswith("_") and m.name not in _NOT_PROVIDERS))


def _factory_id(factory: ProviderFactory) -> str:
    info = getattr(factory, "info", None)
    return info.id if isinstance(info, ProviderInfo) else getattr(factory, "__name__", "")


def discover_builtin_providers() -> tuple[ProviderFactory, ...]:
    """Import every provider module and collect its ``PROVIDER``, sorted by source id.

    A module without ``PROVIDER`` is skipped here; ``tests/unit/test_registry.py`` fails on such a module.
    """
    factories: list[ProviderFactory] = []
    for name in builtin_module_names():
        module = importlib.import_module(f"{__name__}.{name}")
        factory: ProviderFactory | None = getattr(module, "PROVIDER", None)
        if factory is not None:
            factories.append(factory)
    return tuple(sorted(factories, key=_factory_id))


BUILTIN_PROVIDERS: Final[tuple[ProviderFactory, ...]] = discover_builtin_providers()

__all__ = ["BUILTIN_PROVIDERS", "builtin_module_names", "discover_builtin_providers"]
