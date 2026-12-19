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
