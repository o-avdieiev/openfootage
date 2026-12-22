import importlib
import pkgutil
from collections.abc import Iterable
from importlib.metadata import EntryPoint
from typing import ClassVar

import pytest

import openfootage.providers as providers_package
from openfootage.config import Settings
from openfootage.errors import ErrorCode, OpenFootageError
from openfootage.http import HttpClient, create_client
from openfootage.models import MediaType, Origin
from openfootage.providers import BUILTIN_PROVIDERS, builtin_module_names, discover_builtin_providers
from openfootage.providers.base import ProviderFactory, ProviderInfo
from openfootage.registry import ENTRY_POINT_GROUP, Registry, default_entry_points
from tests.providers.fake_provider import Script, make_scripted_provider


def _exported() -> dict[str, ProviderFactory]:
    """Every built-in provider module and the factory it exports as ``PROVIDER``."""
    found: dict[str, ProviderFactory] = {}
    for name in builtin_module_names():
        module = importlib.import_module(f"openfootage.providers.{name}")
        found[name] = module.PROVIDER
    return found


BUILTIN_IDS = {factory.info.id for factory in _exported().values()}  # type: ignore[attr-defined]  # classes expose info


def http() -> HttpClient:
    return HttpClient(create_client(Settings()))


class FakeEntryPoint:
    def __init__(self, name: str, target: object) -> None:
        self.name = name
        self._target = target

    def load(self) -> object:
        if isinstance(self._target, BaseException):
            raise self._target
        return self._target


def eps(*items: FakeEntryPoint) -> "Iterable[EntryPoint]":
    return items  # type: ignore[return-value]  # duck-typed stand-ins for importlib entry points


def no_eps() -> Iterable[EntryPoint]:
    return ()


def load(
    settings: Settings | None = None, builtins: tuple[ProviderFactory, ...] | None = None, external: tuple[FakeEntryPoint, ...] = ()
) -> Registry:
    return Registry.load(
        http(),
        settings or Settings(),
        builtins=BUILTIN_PROVIDERS if builtins is None else builtins,
        entry_points=lambda: eps(*external),
    )


def test_every_provider_module_exports_provider() -> None:
    """A provider module without ``PROVIDER`` would be silently skipped by discovery: catch the forgotten export."""
    names = [m.name for m in pkgutil.iter_modules(providers_package.__path__) if not m.name.startswith("_") and m.name != "base"]
    assert sorted(names) == list(builtin_module_names())
    for name in names:
        module = importlib.import_module(f"openfootage.providers.{name}")
        assert hasattr(module, "PROVIDER"), f"openfootage.providers.{name} does not export PROVIDER"


def test_discovery_matches_exports_sorted_by_id() -> None:
    assert set(discover_builtin_providers()) == set(_exported().values())
    assert discover_builtin_providers() == BUILTIN_PROVIDERS
    ids = [factory.info.id for factory in BUILTIN_PROVIDERS]  # type: ignore[attr-defined]  # classes expose info
    assert ids == sorted(ids)
    assert len(ids) == len(set(ids))
    assert {"nasa", "commons", "pexels", "europeana"} <= set(ids)


def test_builtin_tuple_loads() -> None:
    registry = load()
    assert {row.id for row in registry.sources().sources} == BUILTIN_IDS
    assert all(row.origin is Origin.BUILTIN for row in registry.sources().sources)
    assert registry.warnings == ()


def test_disabled_source_is_excluded_and_requesting_it_fails() -> None:
    off, live = Script(), Script()
    registry = load(builtins=(make_scripted_provider("off", off, default_enabled=False), make_scripted_provider("live", live)))
    assert registry.resolve_sources(None) == ("live",)
    with pytest.raises(OpenFootageError) as exc:
        registry.resolve_sources(["off"])
    assert exc.value.code is ErrorCode.SOURCE_DISABLED
    assert "off by default" in exc.value.model_message()
    assert off.calls == []


def test_get_and_resolve_sources() -> None:
    registry = load(builtins=(make_scripted_provider("bb", Script()), make_scripted_provider("aa", Script())))
    assert registry.get("aa").provider.info.id == "aa"
    assert registry.resolve_sources(None) == ("aa", "bb")
    assert registry.resolve_sources(["bb", "aa", "bb"]) == ("aa", "bb")
    assert registry.resolve_sources([]) == ("aa", "bb")


def test_unknown_requested_source() -> None:
    with pytest.raises(OpenFootageError) as exc:
        load().resolve_sources(["vimeo"])
    assert exc.value.code is ErrorCode.UNKNOWN_SOURCE
    assert "vimeo" in exc.value.model_message()


def test_external_entry_point_loads_with_external_origin() -> None:
    registry = load(builtins=(), external=(FakeEntryPoint("ext", make_scripted_provider("ext", Script())),))
    registered = registry.get("ext")
    assert registered.origin is Origin.EXTERNAL
    assert registry.sources().sources[0].origin is Origin.EXTERNAL


def test_import_error_becomes_warning() -> None:
    registry = load(builtins=(), external=(FakeEntryPoint("broken", ImportError("no module")),))
    assert registry.sources().sources == ()
    [warning] = registry.sources().warnings
    assert warning.code is ErrorCode.PROVIDER_LOAD_FAILED
    assert warning.source == "broken"
    assert "ImportError" in warning.message


def test_factory_error_and_missing_info_become_warnings() -> None:
    def exploding(http: HttpClient, settings: Settings) -> object:
        raise RuntimeError("boom")

    class NoInfo:
        def __init__(self, http: HttpClient, settings: Settings) -> None:
            pass

    registry = load(builtins=(), external=(FakeEntryPoint("x", exploding), FakeEntryPoint("y", NoInfo)))
    assert [w.code for w in registry.warnings] == [ErrorCode.PROVIDER_LOAD_FAILED] * 2
    assert "RuntimeError" in registry.warnings[0].message


def test_protocol_version_mismatch_is_warning() -> None:
    base = make_scripted_provider("future", Script())

    class Future(base):  # type: ignore[valid-type, misc]  # subclass of a dynamically built class
        info: ClassVar[ProviderInfo] = base.info.model_copy(update={"protocol_version": 3})  # type: ignore[attr-defined]

    registry = load(builtins=(), external=(FakeEntryPoint("future", Future),))
    assert registry.sources().sources == ()
    assert "protocol version 3" in registry.warnings[0].message


def test_protocol_1_external_provider_loads_as_video_only() -> None:
    base = make_scripted_provider("old", Script(), media_types=frozenset({MediaType.VIDEO, MediaType.IMAGE}), protocol_version=1)
    registry = load(builtins=(), external=(FakeEntryPoint("old", base),))
    [row] = registry.sources().sources
    assert row.media_types == (MediaType.VIDEO,)
    assert registry.resolve_sources(None, (MediaType.IMAGE,)) == ()


def media_registry() -> Registry:
    both = frozenset({MediaType.VIDEO, MediaType.IMAGE})
    return load(
        builtins=(
            make_scripted_provider("vid", Script()),
            make_scripted_provider("img", Script(), media_types=frozenset({MediaType.IMAGE})),
            make_scripted_provider("both", Script(), media_types=both),
        )
    )


def test_resolve_sources_by_media_type() -> None:
    registry = media_registry()
    assert registry.resolve_sources(None) == ("both", "vid")
    assert registry.resolve_sources(None, (MediaType.IMAGE,)) == ("both", "img")
    assert registry.resolve_sources(None, (MediaType.VIDEO, MediaType.IMAGE)) == ("both", "img", "vid")
    assert registry.resolve_sources(["vid", "img"], (MediaType.VIDEO, MediaType.IMAGE)) == ("img", "vid")


@pytest.mark.parametrize(("source", "media_types", "kind"), [("vid", (MediaType.IMAGE,), "image"), ("img", (MediaType.VIDEO,), "video")])
def test_explicit_source_without_the_media_type_is_invalid(source: str, media_types: tuple[MediaType, ...], kind: str) -> None:
    with pytest.raises(OpenFootageError) as exc:
        media_registry().resolve_sources([source], media_types)
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT
    assert f"source '{source}' has no {kind} results" in exc.value.model_message()


def test_sources_list_media_types() -> None:
    rows = {row.id: row.media_types for row in media_registry().sources().sources}
    assert rows == {"both": (MediaType.VIDEO, MediaType.IMAGE), "img": (MediaType.IMAGE,), "vid": (MediaType.VIDEO,)}


def test_duplicate_id_builtin_wins() -> None:
    builtin = make_scripted_provider("dup", Script())
    registry = load(builtins=(builtin,), external=(FakeEntryPoint("dup", make_scripted_provider("dup", Script())),))
    assert registry.get("dup").origin is Origin.BUILTIN
    [warning] = registry.warnings
    assert warning.code is ErrorCode.PROVIDER_LOAD_FAILED
    assert "duplicate" in warning.message


def test_disable_external_providers_skips_entry_points() -> None:
    called = False

    def entry_points() -> Iterable[EntryPoint]:
        nonlocal called
        called = True
        return ()

    Registry.load(http(), Settings(disable_external_providers=True), builtins=(), entry_points=entry_points)
    assert called is False


def test_requires_key_missing_disables_with_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    base = make_scripted_provider("keyed", Script())

    class Keyed(base):  # type: ignore[valid-type, misc]  # subclass of a dynamically built class
        info: ClassVar[ProviderInfo] = base.info.model_copy(update={"requires_key": "OPENFOOTAGE_TEST_KEY"})  # type: ignore[attr-defined]

    monkeypatch.delenv("OPENFOOTAGE_TEST_KEY", raising=False)
    row = load(builtins=(Keyed,)).sources().sources[0]
    assert row.enabled is False
    assert row.disabled_reason == "missing API key: set OPENFOOTAGE_TEST_KEY"
    monkeypatch.setenv("OPENFOOTAGE_TEST_KEY", "k")
    assert load(builtins=(Keyed,)).sources().sources[0].enabled is True
    monkeypatch.setenv("OPENFOOTAGE_TEST_KEY", "")
    assert load(builtins=(Keyed,)).sources().sources[0].enabled is False


@pytest.mark.parametrize("source", ["pexels", "pixabay", "dvids", "nara", "europeana"])
def test_builtin_key_settings_enable_keyed_sources(monkeypatch: pytest.MonkeyPatch, source: str) -> None:
    env_var = f"OPENFOOTAGE_{source.upper()}_API_KEY"
    base = make_scripted_provider(source, Script())

    class Keyed(base):  # type: ignore[valid-type, misc]  # subclass of a dynamically built class
        info: ClassVar[ProviderInfo] = base.info.model_copy(update={"requires_key": env_var})  # type: ignore[attr-defined]

    monkeypatch.delenv(env_var, raising=False)
    row = load(builtins=(Keyed,)).sources().sources[0]
    assert (row.enabled, row.disabled_reason) == (False, f"missing API key: set {env_var}")
    # Settings passed in code count, not only the process environment.
    keyed = Settings(**{f"{source}_api_key": "k"})  # type: ignore[arg-type]  # field names built from the source id
    assert load(keyed, builtins=(Keyed,)).sources().sources[0].enabled is True
    monkeypatch.setenv(env_var, "k")
    assert load(Settings(**{f"{source}_api_key": None}), builtins=(Keyed,)).sources().sources[0].enabled is False  # type: ignore[arg-type]


def test_enabled_sources_overrides_defaults() -> None:
    builtins = (make_scripted_provider("on", Script()), make_scripted_provider("optin", Script(), default_enabled=False))
    default = load(builtins=builtins)
    assert default.resolve_sources(None) == ("on",)
    assert default.sources().sources[1].disabled_reason == "off by default; enable it with OPENFOOTAGE_ENABLED_SOURCES"
    chosen = load(Settings(enabled_sources=("optin", "ghost")), builtins=builtins)
    assert chosen.resolve_sources(None) == ("optin",)
    assert chosen.sources().sources[0].disabled_reason == "not listed in OPENFOOTAGE_ENABLED_SOURCES"
    [warning] = chosen.warnings
    assert warning.code is ErrorCode.UNKNOWN_SOURCE


def test_default_entry_points_uses_group() -> None:
    assert ENTRY_POINT_GROUP == "openfootage.providers"
    assert list(default_entry_points()) == [ep for ep in default_entry_points() if ep.group == ENTRY_POINT_GROUP]


def test_discovery_skips_a_module_without_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types

    import openfootage.providers as package

    stray = types.ModuleType("openfootage.providers.zz_helpers")
    monkeypatch.setattr(package, "builtin_module_names", lambda: (*builtin_module_names(), "zz_helpers"))
    monkeypatch.setitem(sys.modules, "openfootage.providers.zz_helpers", stray)
    assert package.discover_builtin_providers() == BUILTIN_PROVIDERS
