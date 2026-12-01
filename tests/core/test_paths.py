from __future__ import annotations

from pathlib import Path

import pytest

from untitled3000.core.paths import (
    cache_dir,
    classify_path,
    display_name,
    is_wsl_path,
    normalize_path,
    path_key,
    shell_command_dir,
    wsl_parts,
    wsl_path,
)
from untitled3000.platform import IS_WINDOWS, DriveType, drive_type


def fake_drives(remote: str = "", removable: str = ""):
    calls: list[str] = []

    def dt(root: str) -> DriveType:
        calls.append(root)
        letter = root[:1].upper()
        if letter and letter in remote:
            return "remote"
        if letter and letter in removable:
            return "removable"
        return "local"

    return dt, calls


@pytest.mark.parametrize(
    "path",
    [
        r"\\server\share\dir\file.txt",
        r"\\server\share",
        "//server/share/file.txt",
        r"\\wsl.localhost\Ubuntu\home\me\x.py",
        r"\\wsl$\Ubuntu\home\me\x.py",
        r"\\?\UNC\server\share\file.txt",
        r"\\?\unc\server\share\file.txt",
    ],
)
def test_unc_paths_are_remote(path: str) -> None:
    dt, calls = fake_drives()
    assert classify_path(path, drive_type=dt) == "remote"
    assert calls == []  # pure string decision


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (r"Z:\proj\a.py", "remote"),
        (r"z:\proj\a.py", "remote"),
        ("Z:/proj/a.py", "remote"),
        (r"C:\proj\a.py", "local"),
        (r"E:\usb\a.py", "local"),  # removable counts as local (native events work)
        (r"\\?\Z:\proj\a.py", "remote"),
        (r"\\?\C:\proj\a.py", "local"),
        (r"\\.\pipe\something", "local"),
        (r"\\?\Volume{0000-1111}\x", "local"),
    ],
)
def test_drive_letters(path: str, expected: str) -> None:
    dt, _ = fake_drives(remote="Z", removable="E")
    assert classify_path(path, drive_type=dt) == expected


def test_drive_type_called_with_root() -> None:
    dt, calls = fake_drives(remote="Z")
    classify_path(r"z:\deep\path\file", drive_type=dt)
    assert calls == ["Z:\\"]


def test_posix_paths_use_drive_type_hook() -> None:
    if IS_WINDOWS:
        pytest.skip("posix semantics")
    assert classify_path("/mnt/nfs/x", drive_type=lambda _p: "remote") == "remote"
    assert classify_path("/home/me/x", drive_type=lambda _p: "unknown") == "local"


def test_real_drive_type_of_tmp_is_local(tmp_path) -> None:
    assert classify_path(tmp_path) == "local"
    if IS_WINDOWS:
        assert drive_type(str(tmp_path.anchor)) == "local"
    else:  # the mount table: /tmp is a local disk or tmpfs
        assert drive_type(str(tmp_path)) == "local"


def test_path_key_case_and_trailing_slash() -> None:
    if IS_WINDOWS:
        a = path_key("C:\\Work\\Proj\\")
        b = path_key("c:/work/proj")
        assert a == b
    else:
        assert path_key("/a/b/") == path_key("/a/b")
        assert path_key("/a/B") != path_key("/a/b")
        assert path_key("/a/B", case_insensitive=True) == path_key("/a/b", case_insensitive=True)


# --- WSL paths -------------------------------------------------------------------------------

windows_only = pytest.mark.skipif(not IS_WINDOWS, reason="WSL paths are Windows UNC paths")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (r"\\wsl.localhost\Ubuntu\home\me", ("Ubuntu", "/home/me")),
        ("\\\\wsl$\\Ubuntu\\home\\me\\", ("Ubuntu", "/home/me")),
        ("//wsl.localhost/Ubuntu-22.04/home/me/", ("Ubuntu-22.04", "/home/me")),
        (r"\\WSL.LOCALHOST\ubuntu", ("ubuntu", "/")),
        ("\\\\wsl$\\Ubuntu\\", ("Ubuntu", "/")),
        (r"\\?\UNC\wsl$\Ubuntu\srv\x", ("Ubuntu", "/srv/x")),
        (r"\\?\unc\wsl.localhost\Ubuntu", ("Ubuntu", "/")),
        (r"\\wsl.localhost\Ubuntu\a\..\..\..\b\.", ("Ubuntu", "/b")),
        (r"\\wsl.localhost", None),
        ("\\\\wsl.localhost\\", None),
        (r"\\server\share\x", None),
        (r"\\?\C:\x", None),
        (r"C:\wsl.localhost\Ubuntu", None),
        ("/home/me", None),
    ],
)
def test_wsl_parts(path: str, expected: tuple[str, str] | None) -> None:
    assert wsl_parts(path) == expected


@windows_only
@pytest.mark.parametrize(
    "path",
    [
        r"\\wsl.localhost\Ubuntu-22.04\home\me",
        r"\\wsl$\Ubuntu-22.04\home\me",
        "\\\\wsl$\\Ubuntu-22.04\\home\\me\\",
        "//wsl.localhost/Ubuntu-22.04/home/me/",
        r"\\?\UNC\wsl$\Ubuntu-22.04\home\me",
        r"\\Wsl$\Ubuntu-22.04\home\x\..\me",
    ],
)
def test_normalize_wsl_spellings_to_one_canonical_path(path: str) -> None:
    assert str(normalize_path(path)) == r"\\wsl.localhost\Ubuntu-22.04\home\me"


@windows_only
def test_normalize_wsl_root_keeps_trailing_backslash() -> None:
    root = "\\\\wsl.localhost\\Ubuntu\\"
    for s in (r"\\wsl$\Ubuntu", root, "//wsl.localhost/Ubuntu"):
        p = normalize_path(s)
        assert str(p) == root
        assert p.is_absolute()
    assert normalize_path(r"\\wsl$\Ubuntu\home").parent == normalize_path(r"\\wsl$\Ubuntu")


@windows_only
def test_path_key_unifies_wsl_alias_and_distro_case() -> None:
    a = path_key("\\\\wsl$\\ubuntu-22.04\\home\\me\\")
    b = path_key(r"\\wsl.localhost\Ubuntu-22.04\home\me")
    assert a == b
    assert path_key(r"\\wsl.localhost\Ubuntu\a") != path_key(r"\\wsl.localhost\Debian\a")


def test_wsl_path_builds_canonical_paths() -> None:
    assert str(wsl_path("Ubuntu")) == "\\\\wsl.localhost\\Ubuntu\\"
    assert str(wsl_path("Ubuntu", "/home/me/")) == r"\\wsl.localhost\Ubuntu\home\me"
    assert is_wsl_path(wsl_path("Ubuntu", "/srv"))
    assert not is_wsl_path(r"C:\srv")


def test_display_name() -> None:
    if not IS_WINDOWS:  # a WSL path is a UNC path only for Windows' path rules
        assert display_name("/home/me") == "me"
        assert display_name("/") == "/"
        return
    assert display_name(wsl_path("Ubuntu-22.04")) == "Ubuntu-22.04"
    assert display_name(wsl_path("Ubuntu-22.04", "/home/me")) == "me"
    assert display_name("C:\\") == "C:\\"
    assert display_name(r"\\server\share") == "\\\\server\\share\\"


def test_cache_dir_follows_u3k_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("U3K_HOME", str(tmp_path))
    assert cache_dir() == tmp_path / "cache"
    monkeypatch.delenv("U3K_HOME")
    assert cache_dir().name.lower() in ("cache", "untitled3000")


def test_shell_command_dir(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Where the in-app 'u3k' command writes its launcher (never the real one in tests)."""
    monkeypatch.setenv("U3K_HOME", str(tmp_path))
    assert shell_command_dir() == tmp_path / "bin"
    monkeypatch.delenv("U3K_HOME")
    d = shell_command_dir()
    if IS_WINDOWS:
        assert d.parts[-2:] == ("Untitled3000", "bin") and "Roaming" not in d.parts
    else:
        assert d == Path.home() / ".local" / "bin"


def test_broad_folders_are_home_its_parents_and_roots(tmp_path: Path) -> None:
    """W-20: a loose file there gets language servers without a workspace."""
    from untitled3000.core.paths import is_broad_folder

    home = tmp_path / "users" / "me"
    (home / "code" / "proj").mkdir(parents=True)
    assert is_broad_folder(home, home=home)
    assert is_broad_folder(tmp_path / "users", home=home)
    assert is_broad_folder(tmp_path, home=home)
    assert is_broad_folder(Path(tmp_path.anchor), home=home)
    assert not is_broad_folder(home / "code", home=home)
    assert not is_broad_folder(home / "code" / "proj", home=home)
    assert not is_broad_folder(tmp_path / "other", home=home)
    if IS_WINDOWS:
        assert is_broad_folder(str(home).upper(), home=home)  # case-insensitive
    assert is_broad_folder(Path.home())


@windows_only
def test_broad_folders_in_wsl() -> None:
    from untitled3000.core.paths import is_broad_folder

    for p in ("/", "/home", "/home/me", "/root"):
        assert is_broad_folder(wsl_path("Ubuntu", p)), p
    for p in ("/home/me/proj", "/srv", "/tmp/x"):
        assert not is_broad_folder(wsl_path("Ubuntu", p)), p
