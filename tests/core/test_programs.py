"""Program lookup never searches the current directory (core/programs.py, process.spawn)."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

import pytest

from untitled3000 import platform
from untitled3000.core import programs
from untitled3000.services import process

WINDOWS = sys.platform == "win32"


def _program(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / (f"{name}.exe" if WINDOWS else name)
    p.write_bytes(b"")
    if not WINDOWS:
        p.chmod(0o755)
    return p


@pytest.fixture
def cwd_with_program(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The current directory holds ``planted(.exe)``; the variable that stops Windows from
    looking there is removed (Claude Code's own shells set it)."""
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    here = tmp_path / "start"
    _program(here, "planted")
    monkeypatch.chdir(here)
    return here


def test_which_skips_the_current_directory(cwd_with_program: Path, tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    assert programs.which("planted", path=str(empty)) is None
    assert programs.which("planted", path=os.pathsep.join([".", "", str(empty)])) is None
    on_path = _program(tmp_path / "bin", "planted")
    found = programs.which("planted", path=str(tmp_path / "bin"))
    assert found is not None and os.path.isabs(found)
    assert os.path.normcase(found) == os.path.normcase(on_path)


@pytest.mark.skipif(not WINDOWS, reason="the Windows search order")
def test_shutil_which_would_have_found_it(cwd_with_program: Path, tmp_path: Path) -> None:
    """The bug this module avoids: CPython's which looks in the current directory first."""
    import shutil

    empty = tmp_path / "empty"
    empty.mkdir()
    assert shutil.which("planted", path=str(empty)) is not None


def test_which_with_a_directory_part(tmp_path: Path) -> None:
    p = _program(tmp_path / "x", "tool")
    assert programs.which(str(p)) == str(p)
    if WINDOWS:
        found = programs.which(str(tmp_path / "x" / "tool"))  # PATHEXT
        assert found is not None and os.path.normcase(found) == os.path.normcase(p)
    assert programs.which(str(tmp_path / "x" / "missing")) is None
    assert programs.which("") is None
    assert programs.absolute_program("rel\\x.exe") is None
    assert programs.absolute_program(str(p)) == str(p)


def test_spawn_resolves_a_bare_name_to_an_absolute_path(
    cwd_with_program: Path, tmp_path: Path
) -> None:
    env = {**os.environ, "PATH": str(tmp_path / "nothing")}
    with pytest.raises(FileNotFoundError):
        process.absolute_argv(["planted", "--x"], env)
    real = _program(tmp_path / "bin", "planted")
    env["PATH"] = str(tmp_path / "bin")
    argv = process.absolute_argv(["planted", "--x"], env)
    assert os.path.normcase(argv[0]) == os.path.normcase(real) and argv[1:] == ["--x"]
    assert process.absolute_argv([sys.executable, "-V"]) == [sys.executable, "-V"]


def test_spawn_refuses_a_program_only_in_the_current_directory(
    cwd_with_program: Path, tmp_path: Path
) -> None:
    async def go() -> None:
        await process.run(["planted"], env={**os.environ, "PATH": str(tmp_path / "nothing")})

    with pytest.raises(FileNotFoundError):
        asyncio.run(go())


@pytest.mark.skipif(not WINDOWS, reason="Windows only")
def test_leave_start_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(platform, "ADDED_ENV", set())
    target = tmp_path / "neutral"
    target.mkdir()
    platform.leave_start_directory(target)
    try:
        assert Path.cwd() == target
        assert os.environ.get(platform.NO_CWD_LOOKUP) == "1"
        assert "NoDefaultCurrentDirectoryInExePath" not in platform.user_environment()
    finally:
        os.environ.pop("NoDefaultCurrentDirectoryInExePath", None)


def test_command_line_paths_are_made_absolute_before_leaving(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``untitled3000 .`` opens the folder it was typed in, not the neutral one."""
    from untitled3000.__main__ import absolute_files

    monkeypatch.chdir(tmp_path)
    assert absolute_files([".", "a.txt", str(tmp_path / "b")]) == [
        str(tmp_path),
        str(tmp_path / "a.txt"),
        str(tmp_path / "b"),
    ]
