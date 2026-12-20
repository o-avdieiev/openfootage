import re
from pathlib import Path

import pytest

from openfootage.config import Settings

ROOT = Path(__file__).resolve().parents[2]


def test_settings_defaults() -> None:
    s = Settings()
    assert s.enabled_sources is None
    assert s.provider_timeout_s == 8.0
    assert s.log_level == "WARNING"


def test_settings_env_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENFOOTAGE_CONTACT", "ops@example.org")
    monkeypatch.setenv("OPENFOOTAGE_PROVIDER_TIMEOUT_S", "3.5")
    monkeypatch.setenv("OPENFOOTAGE_DISABLE_EXTERNAL_PROVIDERS", "1")
    monkeypatch.setenv("CONTACT", "ignored@example.org")
    s = Settings()
    assert s.contact == "ops@example.org"
    assert s.provider_timeout_s == 3.5
    assert s.disable_external_providers is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("nasa,commons", ("nasa", "commons")), (" nasa , loc ,", ("nasa", "loc")), ("", None), (" , ", None), ("nasa", ("nasa",))],
)
def test_enabled_sources_parses_comma_list(monkeypatch: pytest.MonkeyPatch, raw: str, expected: tuple[str, ...] | None) -> None:
    monkeypatch.setenv("OPENFOOTAGE_ENABLED_SOURCES", raw)
    assert Settings().enabled_sources == expected


def test_enabled_sources_accepts_sequence() -> None:
    assert Settings(enabled_sources=("nasa",)).enabled_sources == ("nasa",)


def test_env_example_lists_every_setting() -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    listed = {m.group(1).lower() for m in re.finditer(r"^#?\s*OPENFOOTAGE_([A-Z0-9_]+)=", text, flags=re.MULTILINE)}
    assert listed == set(Settings.model_fields)


KEY_FIELDS = ("pexels_api_key", "pixabay_api_key", "dvids_api_key", "nara_api_key", "europeana_api_key")


@pytest.mark.parametrize("field", KEY_FIELDS)
def test_api_key_read_from_env_and_hidden_in_repr(monkeypatch: pytest.MonkeyPatch, field: str) -> None:
    env_var = f"OPENFOOTAGE_{field.upper()}"
    monkeypatch.setenv(env_var, "s3cr3t-value")
    settings = Settings()
    assert settings.api_key(env_var) == "s3cr3t-value"
    assert "s3cr3t-value" not in repr(settings)
    assert "s3cr3t-value" not in str(settings)
    assert "s3cr3t-value" not in settings.model_dump_json()


@pytest.mark.parametrize("field", KEY_FIELDS)
def test_api_key_unset_or_empty_is_none(monkeypatch: pytest.MonkeyPatch, field: str) -> None:
    env_var = f"OPENFOOTAGE_{field.upper()}"
    monkeypatch.delenv(env_var, raising=False)
    assert Settings().api_key(env_var) is None
    monkeypatch.setenv(env_var, "")
    assert Settings().api_key(env_var) is None


def test_api_key_explicit_settings_win_over_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENFOOTAGE_PEXELS_API_KEY", "from-env")
    assert Settings(pexels_api_key=None).api_key("OPENFOOTAGE_PEXELS_API_KEY") is None
    assert Settings(pexels_api_key="explicit").api_key("OPENFOOTAGE_PEXELS_API_KEY") == "explicit"  # type: ignore[arg-type]  # pydantic coerces str to SecretStr


def test_api_key_falls_back_to_environment_for_external_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ACME_FOOTAGE_KEY", "ext")
    monkeypatch.setenv("OPENFOOTAGE_THIRD_PARTY_KEY", "ext2")
    monkeypatch.delenv("UNSET_FOOTAGE_KEY", raising=False)
    settings = Settings()
    assert settings.api_key("ACME_FOOTAGE_KEY") == "ext"
    assert settings.api_key("OPENFOOTAGE_THIRD_PARTY_KEY") == "ext2"
    assert settings.api_key("UNSET_FOOTAGE_KEY") is None
    monkeypatch.setenv("ACME_FOOTAGE_KEY", "")
    assert settings.api_key("ACME_FOOTAGE_KEY") is None


def test_api_key_never_returns_a_non_secret_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENFOOTAGE_CONTACT", "ops@example.org")
    # A plain setting is not an API key field; the lookup falls back to the raw environment.
    assert Settings().api_key("OPENFOOTAGE_CONTACT") == "ops@example.org"
    assert Settings(contact="other").api_key("OPENFOOTAGE_CONTACT") == "ops@example.org"
