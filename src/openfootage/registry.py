"""Provider registry: built-in tuple plus ``openfootage.providers`` entry points, and enablement rules."""

import inspect
import logging
import os
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from importlib.metadata import EntryPoint, entry_points
from typing import Final, Self

from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError, SourceWarning
from openfootage.http import HttpClient
from openfootage.models import Origin, SourceInfo, SourcesResult
from openfootage.providers import BUILTIN_PROVIDERS
from openfootage.providers.base import PROTOCOL_VERSION, Provider, ProviderFactory, ProviderInfo

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP: Final = "openfootage.providers"
NOT_IMPLEMENTED_REASON: Final = "not implemented yet"


def default_entry_points() -> Iterable[EntryPoint]:
    return entry_points(group=ENTRY_POINT_GROUP)


@dataclass(frozen=True)
class RegisteredProvider:
    provider: Provider
    origin: Origin
    enabled: bool
    disabled_reason: str | None


def _load_warning(source: str, detail: str) -> SourceWarning:
    return OpenFootageError(ErrorCode.PROVIDER_LOAD_FAILED, source=source, detail=detail).to_warning()


def _is_implemented(provider: Provider) -> bool:
    # Built-in stubs set a module-level IMPLEMENTED = False until their real implementation lands.
    module = inspect.getmodule(type(provider))
    return bool(getattr(module, "IMPLEMENTED", True))


def _disabled_reason(provider: Provider, settings: Settings) -> str | None:
    info = provider.info
    if not _is_implemented(provider):
        return NOT_IMPLEMENTED_REASON
    if info.requires_key and not os.environ.get(info.requires_key):
        return f"missing API key: set {info.requires_key}"
    if settings.enabled_sources is not None:
        return None if info.id in settings.enabled_sources else "not listed in OPENFOOTAGE_ENABLED_SOURCES"
    if not info.default_enabled:
        return "off by default; enable it with OPENFOOTAGE_ENABLED_SOURCES"
    return None


class Registry:
    def __init__(self, providers: Sequence[RegisteredProvider], warnings: Sequence[SourceWarning] = ()) -> None:
        self._providers = {registered.provider.info.id: registered for registered in providers}
        self.warnings: tuple[SourceWarning, ...] = tuple(warnings)

    @classmethod
    def load(
        cls,
        http: HttpClient,
        settings: Settings,
        *,
        builtins: Sequence[ProviderFactory] = BUILTIN_PROVIDERS,
        entry_points: Callable[[], Iterable[EntryPoint]] = default_entry_points,
    ) -> Self:
        candidates: list[tuple[Provider, Origin]] = [(factory(http, settings), Origin.BUILTIN) for factory in builtins]
        warnings: list[SourceWarning] = []
        if not settings.disable_external_providers:
            for entry_point in entry_points():
                try:
                    factory = entry_point.load()
                    provider = factory(http, settings)
                except Exception as exc:  # a broken third-party package must never take the server down
                    logger.warning("could not load provider entry point %r", entry_point.name, exc_info=True)
                    warnings.append(_load_warning(entry_point.name, type(exc).__name__))
                    continue
                info = getattr(provider, "info", None)
                if not isinstance(info, ProviderInfo):
                    warnings.append(_load_warning(entry_point.name, "provider has no valid ProviderInfo"))
                elif info.protocol_version != PROTOCOL_VERSION:
                    detail = f"protocol version {info.protocol_version}, expected {PROTOCOL_VERSION}"
                    warnings.append(_load_warning(entry_point.name, detail))
                else:
                    candidates.append((provider, Origin.EXTERNAL))
        registered: dict[str, RegisteredProvider] = {}
        for provider, origin in candidates:
            source_id = provider.info.id
            if source_id in registered:
                warnings.append(_load_warning(source_id, f"duplicate source id; the {registered[source_id].origin} provider is kept"))
                continue
            reason = _disabled_reason(provider, settings)
            registered[source_id] = RegisteredProvider(provider=provider, origin=origin, enabled=reason is None, disabled_reason=reason)
        known = set(registered)
        for name in settings.enabled_sources or ():
            if name not in known:
                warnings.append(OpenFootageError(ErrorCode.UNKNOWN_SOURCE, source=name).to_warning())
        return cls(list(registered.values()), warnings)

    def get(self, source: str) -> RegisteredProvider:
        registered = self._providers.get(source)
        if registered is None:
            raise OpenFootageError(ErrorCode.UNKNOWN_SOURCE, source=source)
        if not registered.enabled:
            raise OpenFootageError(ErrorCode.SOURCE_DISABLED, source=source, reason=registered.disabled_reason or "disabled")
        return registered

    def resolve_sources(self, requested: Sequence[str] | None) -> tuple[str, ...]:
        """Sorted ids to search: every enabled source by default, else the requested ones (each must exist and be enabled)."""
        if not requested:
            return tuple(sorted(source for source, registered in self._providers.items() if registered.enabled))
        return tuple(sorted({self.get(source).provider.info.id for source in requested}))

    def sources(self) -> SourcesResult:
        rows = []
        for source in sorted(self._providers):
            registered = self._providers[source]
            info = registered.provider.info
            rows.append(
                SourceInfo(
                    id=info.id,
                    name=info.name,
                    enabled=registered.enabled,
                    disabled_reason=registered.disabled_reason,
                    origin=registered.origin,
                    license_summary=info.license_summary,
                    homepage=info.homepage,
                    terms_url=info.terms_url,
                )
            )
        return SourcesResult(sources=tuple(rows), warnings=self.warnings)
