from __future__ import annotations

from pathlib import Path

import pytest

from untitled3000.core.folder_choices import (
    FolderChoice,
    PinnedRoot,
    folder_choices,
    parse_pinned_roots,
)
from untitled3000.core.paths import normalize_path, wsl_path
from untitled3000.core.wsl import Distro
from untitled3000.platform import IS_WINDOWS


def test_browse_only_without_anything() -> None:
    assert folder_choices() == [FolderChoice("browse", "Browse…")]


def test_sections_in_order_with_wsl(tmp_path: Path) -> None:
    a, b = normalize_path(tmp_path / "a"), normalize_path(tmp_path / "b")
    work = normalize_path(tmp_path / "work")
    choices = folder_choices(
        recent=[a, b],
        pinned=[PinnedRoot(work, "Work"), PinnedRoot(a)],  # a is already listed (recent)
        distros=[
            Distro("Ubuntu-22.04", running=True, homes=("me", "test")),
            Distro("Debian"),
        ],
        current=b,  # the open project is not offered
    )
    assert [(c.kind, c.title, c.path, c.note) for c in choices] == [
        ("browse", "Browse…", None, ""),
        ("recent", "a", a, ""),
        ("pinned", "Work", work, ""),
        ("wsl", "Ubuntu-22.04: /", wsl_path("Ubuntu-22.04"), ""),
        ("wsl", "Ubuntu-22.04: /home/me", wsl_path("Ubuntu-22.04", "/home/me"), ""),
        ("wsl", "Ubuntu-22.04: /home/test", wsl_path("Ubuntu-22.04", "/home/test"), ""),
        ("wsl", "Debian: /", wsl_path("Debian"), "not running"),
    ]
    assert [c.section for c in choices[:4]] == ["", "Recent", "Pinned", "Linux (WSL)"]


@pytest.mark.skipif(not IS_WINDOWS, reason="WSL paths are Windows UNC paths")
def test_recent_wsl_project_is_not_repeated_in_the_wsl_section() -> None:
    recent = [normalize_path(r"\\wsl$\Ubuntu\home\me")]
    choices = folder_choices(recent=recent, distros=[Distro("ubuntu", True, ("me",))])
    assert [(c.kind, c.title) for c in choices] == [
        ("browse", "Browse…"),
        ("recent", "me"),
        ("wsl", "ubuntu: /"),
    ]
    root = folder_choices(recent=[wsl_path("Ubuntu")])[1]
    assert root.title == "Ubuntu"  # display name of a distribution root


def test_parse_pinned_roots(tmp_path: Path) -> None:
    value = [
        str(tmp_path / "x"),
        {"path": str(tmp_path / "y"), "name": " Y projects "},
        {"name": "no path"},
        "",
        42,
        {"path": "~"},
    ]
    assert parse_pinned_roots(value) == [
        PinnedRoot(normalize_path(tmp_path / "x")),
        PinnedRoot(normalize_path(tmp_path / "y"), "Y projects"),
        PinnedRoot(normalize_path(Path.home())),
    ]
    assert parse_pinned_roots("C:/x") == []
    assert parse_pinned_roots(None) == []
    if IS_WINDOWS:
        assert parse_pinned_roots([r"\\wsl$\Ubuntu\srv"]) == [
            PinnedRoot(wsl_path("Ubuntu", "/srv"))
        ]
