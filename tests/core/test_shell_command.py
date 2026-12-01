"""The ``u3k`` shell command: launcher scripts, user-PATH edits, install / uninstall.

Nothing here touches the real PATH, registry or home: the user PATH is a fake and every
folder is a temp folder.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from untitled3000.core import shell_command as sc
from untitled3000.core.shell_command import LaunchTarget


class FakeUserPath:
    def __init__(self, value: str = "") -> None:
        self.value = value
        self.writes = 0

    def read(self) -> str:
        return self.value

    def write(self, value: str) -> None:
        self.value = value
        self.writes += 1


# == launch target =============================================================================


def test_launch_target_of_an_installed_build() -> None:
    exe = r"C:\Users\me\Untitled 3000\untitled3000.exe"
    assert sc.launch_target(
        frozen=True, executable=exe, environ={"APPIMAGE": "/x"}, windows=True
    ) == LaunchTarget(exe)
    mac = "/Applications/Untitled 3000.app/Contents/MacOS/untitled3000"
    assert sc.launch_target(frozen=True, executable=mac, environ={}, windows=False) == (
        LaunchTarget(mac)
    )


def test_launch_target_of_an_appimage_is_the_image_not_its_mount() -> None:
    inside = "/tmp/.mount_untitlXYZ/usr/lib/untitled3000/untitled3000"
    image = "/home/me/Apps/untitled3000-x86_64.AppImage"
    assert sc.launch_target(
        frozen=True, executable=inside, environ={"APPIMAGE": image}, windows=False
    ) == LaunchTarget(image)


def test_launch_target_from_source_runs_this_python() -> None:
    py = r"D:\src\.venv\Scripts\python.exe"
    pyw = r"D:\src\.venv\Scripts\pythonw.exe"
    assert sc.launch_target(
        frozen=False, executable=py, environ={}, windows=True, exists=lambda p: p == pyw
    ) == LaunchTarget(pyw, ("-m", "untitled3000"))
    assert sc.launch_target(
        frozen=False, executable=py, environ={}, windows=True, exists=lambda p: False
    ) == LaunchTarget(py, ("-m", "untitled3000"))
    assert sc.launch_target(
        frozen=False, executable="/src/.venv/bin/python", environ={}, windows=False
    ) == LaunchTarget("/src/.venv/bin/python", ("-m", "untitled3000"))


# == scripts ===================================================================================


def test_windows_script_starts_detached_with_all_arguments() -> None:
    text = sc.windows_script(LaunchTarget(r"C:\100% sure\untitled3000.exe", ("-m", "x")))
    lines = text.split("\r\n")
    assert lines[0] == "@echo off"
    assert sc.MARKER in lines[1]
    # start "" = no window title; %% = a literal percent sign; %* = the arguments as typed
    assert lines[2] == r'start "" "C:\100%% sure\untitled3000.exe" "-m" "x" %*'
    assert text.endswith("\r\n") and "\n" not in text.replace("\r\n", "")


def test_setup_launcher_finds_the_editor_next_to_its_folder() -> None:
    assert r'start "" "%~dp0..\untitled3000.exe" %*' in sc.SETUP_LAUNCHER
    assert sc.MARKER in sc.SETUP_LAUNCHER


def test_posix_script_quotes_the_program() -> None:
    text = sc.posix_script(LaunchTarget("/home/me/My Apps/it's.AppImage"))
    lines = text.splitlines()
    assert lines[0] == "#!/bin/sh"
    assert sc.MARKER in lines[1]
    assert lines[2] == ("nohup '/home/me/My Apps/it'\"'\"'s.AppImage' \"$@\" >/dev/null 2>&1 &")


@pytest.mark.skipif(os.name != "posix", reason="runs the shell script")
def test_posix_script_passes_arguments_and_folder(tmp_path: Path) -> None:
    out = tmp_path / "out.txt"
    code = (
        "import os, sys, pathlib; "
        f"pathlib.Path({str(out)!r}).write_text(repr(sys.argv[1:]) + '|' + os.getcwd())"
    )
    script = tmp_path / "u3k"
    script.write_text(sc.posix_script(LaunchTarget(sys.executable, ("-c", code))))
    cwd = tmp_path / "a folder"
    cwd.mkdir()
    started = time.monotonic()
    subprocess.run(["sh", str(script), ".", "my file.py", "x&y"], cwd=cwd, check=True)
    assert time.monotonic() - started < 5  # returns at once (the program runs detached)
    deadline = time.monotonic() + 20
    while not out.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    time.sleep(0.1)
    assert out.read_text() == f"{['.', 'my file.py', 'x&y']!r}|{cwd}"


# == PATH strings ==============================================================================


def test_path_with_appends_once_case_insensitively_on_windows() -> None:
    entry = r"C:\Users\me\AppData\Local\Untitled3000\bin"
    assert sc.path_with("", entry, windows=True) == entry
    assert sc.path_with(r"C:\a;C:\b", entry, windows=True) == rf"C:\a;C:\b;{entry}"
    assert sc.path_with("C:\\a;", entry, windows=True) == f"C:\\a;{entry}"
    for spelling in (entry.upper(), entry + "\\", f'"{entry}"', entry.replace("\\", "/")):
        assert sc.path_with(rf"C:\a;{spelling};C:\b", entry, windows=True) is None, spelling


def test_path_with_expands_variables() -> None:
    entry = r"C:\Users\me\AppData\Local\Untitled3000\bin"

    def expand(s: str) -> str:
        return s.replace("%LOCALAPPDATA%", r"C:\Users\me\AppData\Local")

    stored = r"%LOCALAPPDATA%\Untitled3000\bin;C:\a"
    assert sc.path_with(stored, entry, windows=True, expand=expand) is None
    assert sc.path_with(stored, entry, windows=True) is not None


def test_path_without_removes_every_spelling_and_keeps_the_rest() -> None:
    entry = r"C:\Tools\bin"
    value = r"C:\a;;c:\tools\BIN\;C:\b;C:\Tools\bin;%X%\y"
    assert sc.path_without(value, entry, windows=True) == r"C:\a;;C:\b;%X%\y"
    assert sc.path_without(r"C:\a;C:\b", entry, windows=True) is None
    assert sc.path_without(entry, entry, windows=True) == ""


def test_posix_path_is_case_sensitive() -> None:
    assert sc.path_contains("/usr/bin:/home/me/.local/bin/", "/home/me/.local/bin", windows=False)
    assert not sc.path_contains(
        "/usr/bin:/home/me/.LOCAL/bin", "/home/me/.local/bin", windows=False
    )
    assert sc.path_with("/usr/bin", "/x", windows=False) == "/usr/bin:/x"
    assert sc.path_without("/x:/usr/bin:/x", "/x", windows=False) == "/usr/bin"


# == install / uninstall =======================================================================

TARGET = LaunchTarget(r"C:\Apps\Untitled 3000\untitled3000.exe")


def test_windows_install_is_idempotent_and_uninstall_removes_only_ours(tmp_path: Path) -> None:
    bin_dir = tmp_path / "Untitled3000" / "bin"
    user_path = FakeUserPath(r"C:\Windows;C:\Other")
    r = sc.install(TARGET, bin_dir, windows=True, user_path=user_path)
    script = bin_dir / "u3k.cmd"
    assert r.script == script and r.changed and r.on_path
    assert script.read_bytes() == sc.windows_script(TARGET).encode()
    assert user_path.value == rf"C:\Windows;C:\Other;{bin_dir}"
    assert "new terminal" in r.message

    again = sc.install(TARGET, bin_dir, windows=True, user_path=user_path)
    assert not again.changed and user_path.writes == 1
    assert "Already installed" in again.message

    moved = LaunchTarget(r"D:\Portable\untitled3000.exe")
    assert sc.install(moved, bin_dir, windows=True, user_path=user_path).changed
    assert "Portable" in script.read_text() and user_path.writes == 1

    (bin_dir / "other.txt").write_text("someone else's")
    r = sc.uninstall(bin_dir, windows=True, user_path=user_path)
    assert r.changed and not script.exists()
    assert user_path.value == r"C:\Windows;C:\Other"
    assert (bin_dir / "other.txt").exists()  # not ours: the folder stays

    (bin_dir / "other.txt").unlink()
    sc.install(TARGET, bin_dir, windows=True, user_path=user_path)
    sc.uninstall(bin_dir, windows=True, user_path=user_path)
    assert not bin_dir.exists()  # empty: removed

    r = sc.uninstall(bin_dir, windows=True, user_path=user_path)
    assert not r.changed and "No 'u3k' command" in r.message


def test_install_never_replaces_a_foreign_u3k(tmp_path: Path) -> None:
    script = tmp_path / "u3k"
    script.write_text("#!/bin/sh\necho mine\n")
    with pytest.raises(sc.ShellCommandError, match="not written by Untitled 3000"):
        sc.install(TARGET, tmp_path, windows=False)
    r = sc.uninstall(tmp_path, windows=False)
    assert script.read_text() == "#!/bin/sh\necho mine\n"
    assert not r.changed and "left alone" in r.message


def test_install_reports_a_bin_folder_that_is_not_on_path(tmp_path: Path) -> None:
    bin_dir = tmp_path / ".local" / "bin"
    target = LaunchTarget("/opt/u3k.AppImage")
    r = sc.install(target, bin_dir, windows=False, inherited_path="/usr/bin:/bin")
    assert r.changed and not r.on_path
    assert f'export PATH="{bin_dir}:$PATH"' in r.message
    assert (bin_dir / "u3k").read_text() == sc.posix_script(target)
    if os.name == "posix":
        assert (bin_dir / "u3k").stat().st_mode & 0o111 == 0o111
    if os.name == "posix":  # ":" separates PATH entries; a Windows temp path has one too
        r = sc.install(target, bin_dir, windows=False, inherited_path=f"/usr/bin:{bin_dir}")
        assert not r.changed and r.on_path and "u3k ." in r.message
    r = sc.uninstall(bin_dir, windows=False)
    assert r.changed and not (bin_dir / "u3k").exists() and bin_dir.is_dir()  # shared folder


def test_windows_install_defers_to_setups_launcher(tmp_path: Path) -> None:
    setup_bin = tmp_path / "Programs" / "Untitled 3000" / "bin"
    setup_bin.mkdir(parents=True)
    (setup_bin / "u3k.cmd").write_bytes(sc.SETUP_LAUNCHER.encode())
    bin_dir = tmp_path / "data" / "bin"
    user_path = FakeUserPath(f"C:\\Windows;{setup_bin}\\")
    r = sc.install(TARGET, bin_dir, windows=True, user_path=user_path, setup_bin_dir=setup_bin)
    assert not r.changed and r.script == setup_bin / "u3k.cmd" and "Setup" in r.message
    assert not bin_dir.exists() and user_path.writes == 0
    r = sc.uninstall(bin_dir, windows=True, user_path=user_path, setup_bin_dir=setup_bin)
    assert not r.changed and "installed by Setup" in r.message
    assert (setup_bin / "u3k.cmd").exists() and user_path.writes == 0

    # Setup's task was unticked (folder no longer on PATH): the command installs its own
    user_path.value = r"C:\Windows"
    r = sc.install(TARGET, bin_dir, windows=True, user_path=user_path, setup_bin_dir=setup_bin)
    assert r.changed and r.script == bin_dir / "u3k.cmd"


def test_windows_install_reports_registry_failures(tmp_path: Path) -> None:
    class Broken(FakeUserPath):
        def write(self, value: str) -> None:
            raise PermissionError("denied")

    with pytest.raises(sc.ShellCommandError, match="user PATH"):
        sc.install(TARGET, tmp_path, windows=True, user_path=Broken())
    with pytest.raises(sc.ShellCommandError, match="cannot be changed"):
        sc.install(TARGET, tmp_path / "x", windows=True, user_path=None)
