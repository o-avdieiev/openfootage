from importlib.metadata import version

import pytest

import openfootage
from openfootage import cli


def test_version_is_exposed() -> None:
    assert openfootage.__version__ == version("openfootage")


def test_console_script_prints_help(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("sys.argv", ["openfootage", "--help"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 0
    assert "openfootage" in capsys.readouterr().out
