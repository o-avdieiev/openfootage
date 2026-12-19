"""Download paths: generated names, Windows-reserved names, length budget and containment under the download root."""

from pathlib import Path

import pytest

from openfootage import download as dl
from openfootage.errors import ErrorCode, OpenFootageError

WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


@pytest.mark.parametrize("title", ["CON", "nul.txt", "COM1", "lpt9", "aux"])
def test_windows_reserved_titles_are_stripped(title: str) -> None:
    name = dl.safe_filename("nasa", "x", "r", title, "mp4")
    slug = name.removesuffix(".mp4").split("-", 2)[2]
    assert slug.upper() not in WINDOWS_RESERVED
    assert slug == "clip" or "-" in slug  # "nul.txt" becomes the harmless "nul-txt"


@pytest.mark.parametrize("title", ["a:b", "C:\\Windows\\system32", "con:", 'x<>|?*"y'])
def test_forbidden_characters_stripped(title: str) -> None:
    name = dl.safe_filename("nasa", "x", "r", title, "mp4")
    assert not set(name) & set(':\\/<>|?*"')


@pytest.mark.parametrize(
    ("title", "clip_id"),
    [("../../etc/passwd", "x"), ("..", ".."), ("/absolute/path", "/abs"), ("..\\..\\win", "..\\x"), ("t", "../../../../tmp/x")],
)
def test_traversal_cannot_escape_root(tmp_path: Path, title: str, clip_id: str) -> None:
    root = tmp_path / "root"
    path = dl.target_path(root, dl.safe_filename("nasa", clip_id, "r", title, "mp4"))
    assert path.parent == root.resolve()
    assert path.is_relative_to(root.resolve())


@pytest.mark.parametrize("filename", ["../x.mp4", "a/b.mp4", "a\\b.mp4", "..", ".", "", ".hidden.mp4"])
def test_target_path_rejects_unsafe_names(tmp_path: Path, filename: str) -> None:
    with pytest.raises(OpenFootageError) as exc:
        dl.target_path(tmp_path, filename)
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT


def test_long_titles_fit_the_path_budget(tmp_path: Path) -> None:
    root = tmp_path / ("d" * max(1, 120 - len(str(tmp_path.resolve()))))
    path = dl.target_path(root, dl.safe_filename("internet_archive", "x", "r", "word " * 100, "mp4"))
    assert len(str(dl.sidecar_for(path))) <= dl.MAX_PATH_CHARS
    assert path.name.startswith("internet_archive-")
    assert path.suffix == ".mp4"


def test_root_too_long_for_any_name(tmp_path: Path) -> None:
    root = tmp_path / ("d" * 190)
    with pytest.raises(OpenFootageError) as exc:
        dl.target_path(root, dl.safe_filename("nasa", "x", "r", "title", "mp4"))
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT


def test_symlinked_root_is_resolved(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    path = dl.target_path(link, dl.safe_filename("nasa", "x", "r", "t", "mp4"))
    assert path.parent == real.resolve()


def test_symlinked_target_escaping_root_is_rejected(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.mp4"
    name = dl.safe_filename("nasa", "x", "r", "t", "mp4")
    (root / name).symlink_to(outside)
    with pytest.raises(OpenFootageError) as exc:
        dl.target_path(root, name)
    assert exc.value.code is ErrorCode.INVALID_ARGUMENT
