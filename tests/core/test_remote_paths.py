"""Paths from another system (container, board, plugin backend, debug adapter) never leave the
folder they are joined to (review B-7a): ``core.paths.safe_join`` and every caller."""

from __future__ import annotations

from pathlib import Path

import pytest

from untitled3000.core import docker_packages as dp
from untitled3000.core.docker import ContainerMapper, PathMapping
from untitled3000.core.mpy_paths import DevicePathMapper
from untitled3000.core.paths import (
    foreign_unc,
    openable_from_remote,
    safe_join,
    safe_parts,
    windows_safe,
)
from untitled3000.core.plugin_backend import BackendPaths
from untitled3000.platform import IS_WINDOWS

# names a hostile container / board / adapter could report
HOSTILE = [
    r"\\evil\share\x.py",
    "C:x.py",
    r"C:\Windows\win.ini",
    "con.py",
    "nul",
    "com3",
    "a.py.",
    "..",
]


def test_safe_parts() -> None:
    assert safe_parts("a/b/./c.py", windows=True) == ["a", "b", "c.py"]
    assert safe_parts("", windows=True) == []
    assert safe_parts("/x//y/", windows=True) == ["x", "y"]
    assert safe_parts("a/../b", windows=False) is None
    assert safe_parts("a\0b", windows=False) is None
    for name in HOSTILE:
        assert safe_parts(f"pkg/{name}", windows=True) is None, name
    # POSIX: backslashes and colons are ordinary characters
    assert safe_parts(r"a\b:c", windows=False) == [r"a\b:c"]


def test_safe_join() -> None:
    root = Path("proj")
    assert safe_join(root, "a/b.py") == root / "a" / "b.py"
    assert safe_join(root, "") == root
    assert safe_join(root, r"\\evil\share\x.py", windows=True) is None
    assert safe_join(root, "sub/C:/x.py", windows=True) is None
    assert safe_join(root, "../x.py", windows=False) is None


def test_windows_safe_moved_but_still_exported() -> None:
    assert dp.windows_safe is windows_safe
    for bad in ("nul", "con.py", "COM3", "lpt1.txt", "a:b", "x.", "x ", ""):
        assert not windows_safe(bad), bad
    assert windows_safe("console.py") and windows_safe("main.py")


def test_foreign_unc() -> None:
    for p in (r"\\evil\share\x.py", "//evil/share/x.py", r"\\?\UNC\evil\s\x", r"\\.\pipe\p"):
        assert foreign_unc(p, windows=True), p
    for p in (
        r"C:\proj\x.py",
        r"\\wsl.localhost\Ubuntu\home\x.py",
        r"\\wsl$\Ubuntu\x.py",
        r"\\?\C:\long\x.py",
        "relative.py",
    ):
        assert not foreign_unc(p, windows=True), p
    assert not foreign_unc("//evil/share/x.py", windows=False)


def test_openable_from_remote() -> None:
    assert openable_from_remote(r"C:\proj\x.py", [], windows=True)
    assert not openable_from_remote(r"\\evil\share\x.py", [r"C:\proj"], windows=True)
    # a project on a share keeps working
    share = r"\\nas\work\proj"
    assert openable_from_remote(share + r"\pkg\x.py", [None, share], windows=True)
    assert openable_from_remote(r"\\NAS\Work\Proj\x.py", [share], windows=True)
    assert not openable_from_remote(r"\\nas\work\projX\x.py", [share], windows=True)


def test_container_mapper_to_editor_stays_in_the_mount() -> None:
    root = str(Path("proj").absolute())
    m = ContainerMapper((PathMapping(root, "/app", root),))
    assert m.to_editor("/app/a/b.py") == Path(root, "a", "b.py")
    if IS_WINDOWS:
        assert m.to_editor("/app/\\\\evil\\share\\x.py") is None
        assert m.to_editor("/app/C:/x.py") is None
        assert m.to_editor("/app/con.py") is None


def test_docker_packages_local_path(tmp_path: Path) -> None:
    from untitled3000.core.docker_packages import CopiedRoot, Manifest

    m = Manifest("web", "sha256:a", roots=(CopiedRoot("/site", "/site", "0"),))
    assert dp.local_path(tmp_path, m, "/site/pkg/x.py") == tmp_path / "0" / "pkg" / "x.py"
    if IS_WINDOWS:
        assert dp.local_path(tmp_path, m, "/site/\\\\evil\\s\\x.py") is None
        assert dp.local_path(tmp_path, m, "/site/D:x.py") is None


def test_backend_paths_docker_windows() -> None:
    paths = BackendPaths("docker", windows=True, mounts=((r"C:\proj", "/app"),))
    assert paths.to_local("/app/a/b.py") == r"C:\proj\a\b.py"
    assert paths.to_local("/app") == r"C:\proj"
    for name in HOSTILE[:-1]:
        got = paths.to_local(f"/app/{name}")
        # refused, or (a backslash taken as a separator) still inside the mount
        assert got is None or got.startswith("C:\\proj\\"), (name, got)
    assert paths.to_local("/app/C:x.py") is None
    assert paths.to_local("/app/con.py") is None
    # the most specific mount decides: an unsafe name there does not fall back to "/"
    nested = BackendPaths("docker", windows=True, mounts=((r"C:\all", "/"), (r"C:\p", "/app")))
    assert nested.to_local("/app/C:x") is None


def test_backend_paths_docker_posix() -> None:
    paths = BackendPaths("docker", windows=False, mounts=(("/home/me/p", "/app"),))
    assert paths.to_local("/app/a.py") == "/home/me/p/a.py"
    assert paths.to_local("/app/../etc/passwd") is None


@pytest.mark.parametrize("name", HOSTILE[:-1])
def test_device_path_mapper(tmp_path: Path, name: str) -> None:
    m = DevicePathMapper(tmp_path, "/")
    assert m.to_local("/lib/x.py") == tmp_path / "lib" / "x.py"
    got = m.to_local(f"/lib/{name}")
    # refused, or (a backslash taken as a separator) still inside the mirrored folder
    assert got is None or got.is_relative_to(tmp_path), got
    if IS_WINDOWS and "\\" not in name:
        assert got is None
