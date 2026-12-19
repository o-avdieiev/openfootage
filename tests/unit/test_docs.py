"""Documentation stays in step with the code: settings, sources, error codes and client examples."""

import json
import re
from pathlib import Path
from typing import Final

import pytest

from openfootage.config import Settings
from openfootage.errors import ErrorCode
from openfootage.providers import BUILTIN_PROVIDERS

ROOT: Final = Path(__file__).resolve().parents[2]
EXAMPLES: Final = sorted((ROOT / "examples").glob("*.json"))


def _env_names() -> list[str]:
    return [f"OPENFOOTAGE_{name.upper()}" for name in Settings.model_fields]


def _readme_env_table() -> str:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## Configuration", 1)[1].split("\n## ", 1)[0]
    return section


@pytest.mark.parametrize("env_name", _env_names())
def test_every_setting_is_in_readme_env_table(env_name: str) -> None:
    assert f"| `{env_name}` |" in _readme_env_table()


@pytest.mark.parametrize("env_name", _env_names())
def test_every_setting_is_in_env_example(env_name: str) -> None:
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    assert any(re.match(rf"^#?\s*{env_name}=", line) for line in lines)


@pytest.mark.parametrize("source_id", sorted(factory.info.id for factory in BUILTIN_PROVIDERS))  # type: ignore[attr-defined]  # classes expose info as a ClassVar
def test_every_builtin_provider_has_a_linked_source_page(source_id: str) -> None:
    assert (ROOT / "docs" / "sources" / f"{source_id}.md").is_file()
    index = (ROOT / "docs" / "sources" / "README.md").read_text(encoding="utf-8")
    assert f"]({source_id}.md)" in index


@pytest.mark.parametrize("code", [code.value for code in ErrorCode])
def test_every_error_code_is_documented(code: str) -> None:
    assert f"| `{code}` |" in (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")


def test_examples_exist() -> None:
    assert {path.name for path in EXAMPLES} == {"mcp.json", "claude-desktop.json", "cursor.json"}


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda path: path.name)
def test_example_config_parses_and_runs_serve(path: Path) -> None:
    config = json.loads(path.read_text(encoding="utf-8"))
    server = config["mcpServers"]["openfootage"]
    assert server["command"] == "uvx"
    assert server["args"][-2:] == ["openfootage", "serve"]


def test_readme_has_required_notices() -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for heading in ("## Trademarks and affiliation", "## Privacy", "## How licenses are reported"):
        assert heading in readme
    assert "include_unknown=true" in readme
    assert "not legal advice" in readme
    assert "mcp-name" not in readme
