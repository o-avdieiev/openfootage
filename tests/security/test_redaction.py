import ast
import subprocess
import sys
from pathlib import Path

import pytest

from openfootage.redact import SECRET_PARAMS, redact_text, redact_url

SRC = Path(__file__).resolve().parents[2] / "src" / "openfootage"


@pytest.mark.parametrize("param", sorted(SECRET_PARAMS))
def test_redact_url_all_secret_params(param: str) -> None:
    url = f"https://api.example.org/v1/search?q=cats&{param}=s3cr3t&page=2"
    redacted = redact_url(url)
    assert "s3cr3t" not in redacted
    assert f"{param}=REDACTED" in redacted


def test_redact_url_is_case_insensitive_on_names() -> None:
    assert "s3cr3t" not in redact_url("https://a.example/?API_KEY=s3cr3t")


def test_redact_url_keeps_other_params() -> None:
    url = "https://api.example.org/v1/search?q=apollo%2011&page=2&key=abc#frag"
    assert redact_url(url) == "https://api.example.org/v1/search?q=apollo%2011&page=2&key=REDACTED#frag"
    plain = "https://images-api.nasa.gov/search?q=moon&media_type=video"
    assert redact_url(plain) == plain
    assert redact_url("https://example.org/path") == "https://example.org/path"


def test_redact_text_inside_sentences() -> None:
    text = 'Request to https://x.example/a?token=T0K3N&q=1 failed; retry with key=ABC123 or "api_key=XYZ".'
    out = redact_text(text)
    for secret in ("T0K3N", "ABC123", "XYZ"):
        assert secret not in out
    assert "q=1" in out
    assert "failed; retry with" in out


def _internal_imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("openfootage"):
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if alias.name.startswith("openfootage"))
    return found


def _module_name(path: Path) -> str:
    rel = path.relative_to(SRC.parent).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _graph() -> dict[str, set[str]]:
    modules = {_module_name(p): p for p in SRC.rglob("*.py")}
    return {name: {m for m in _internal_imports(path) if m in modules and m != name} for name, path in modules.items()}


def test_import_direction_of_foundation_modules() -> None:
    graph = _graph()
    assert graph["openfootage.redact"] == set()
    assert graph["openfootage.config"] == set()
    assert graph["openfootage.errors"] <= {"openfootage.redact"}
    assert graph["openfootage.models"] <= {"openfootage.errors"}


def test_import_graph_has_no_cycles() -> None:
    graph = _graph()
    state: dict[str, int] = {}

    def visit(node: str, trail: tuple[str, ...]) -> None:
        if state.get(node) == 2:
            return
        assert state.get(node) != 1, f"import cycle: {' -> '.join((*trail, node))}"
        state[node] = 1
        for dep in sorted(graph[node]):
            if dep != "openfootage":
                visit(dep, (*trail, node))
        state[node] = 2

    for name in sorted(graph):
        visit(name, ())
    for name in sorted(graph):
        if name.endswith("__main__"):
            continue
        result = subprocess.run([sys.executable, "-c", f"import {name}"], capture_output=True, text=True, check=False)
        assert result.returncode == 0, (name, result.stderr)


@pytest.mark.parametrize("param", ["wskey", "x-api-key"])
def test_v02_key_params_are_secret(param: str) -> None:
    assert param in SECRET_PARAMS
    assert "s3cr3t" not in redact_url(f"https://api.example.org/s?{param}=s3cr3t&q=1")
    assert "s3cr3t" not in redact_text(f"failed with {param}=s3cr3t here")


@pytest.mark.parametrize("param", ["client_id", "client_secret"])
def test_v03_oauth_params_are_secret(param: str) -> None:
    assert param in SECRET_PARAMS
    assert "s3cr3t" not in redact_url(f"https://api.example.org/token?{param}=s3cr3t&grant_type=client_credentials")
    assert "s3cr3t" not in redact_text(f"failed with {param}=s3cr3t here")
