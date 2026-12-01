"""Pure helpers of the file tree operations (core/fileops.py)."""

from __future__ import annotations

import errno
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from untitled3000.core import fileops
from untitled3000.platform import DriveType


@pytest.mark.parametrize(
    ("name", "fragment"),
    [
        ("", "required"),
        ("   ", "required"),
        (".", "not a valid name"),
        ("..", "not a valid name"),
        ("a<b", "can't contain <"),
        ('a"b|c', "can't contain \" |"),
        ("a/b", "can't contain /"),
        ("a\\b", "can't contain \\"),
        ("tab\there", "can't contain \\t"),
        ("name.", "end with a dot"),
        ("name ", "end with a dot or a space"),
        (" name", "start with a space"),
        ("CON", "reserved"),
        ("con.txt", "reserved"),
        ("Lpt1.log", "reserved"),
        ("x" * 256, "too long"),
    ],
)
def test_validate_name_rejects(name: str, fragment: str) -> None:
    assert fragment in fileops.validate_name(name)


@pytest.mark.parametrize("name", ["a.py", ".gitignore", "CONSOLE.md", "com10", "zażółć.txt"])
def test_validate_name_accepts(name: str) -> None:
    assert fileops.validate_name(name) == ""


def test_validate_name_existing_siblings_case_insensitive() -> None:
    assert "already exists" in fileops.validate_name("README.md", ["readme.MD", "b"])
    # renaming: the item's own name (or a case-only change) is fine
    assert fileops.validate_name("Readme.md", ["readme.md"], current="readme.md") == ""
    assert "already exists" in fileops.validate_name("b", ["readme.md", "b"], current="readme.md")


def test_remap_path_file_folder_and_unrelated(tmp_path: Path) -> None:
    old, new = tmp_path / "pkg", tmp_path / "lib"
    assert fileops.remap_path(old, old, new) == new
    assert fileops.remap_path(old / "a" / "b.py", old, new) == new / "a" / "b.py"
    assert fileops.remap_path(tmp_path / "pkg2" / "x.py", old, new) is None  # prefix ≠ inside
    assert fileops.remap_path(tmp_path / "other.py", old, new) is None


def test_is_inside_is_case_insensitive_on_windows(tmp_path: Path) -> None:
    import sys

    assert fileops.is_inside(tmp_path / "a" / "b", tmp_path / "a")
    assert not fileops.is_inside(tmp_path / "ab", tmp_path / "a")
    if sys.platform == "win32":
        assert fileops.is_inside(Path(str(tmp_path / "A" / "b").upper()), tmp_path / "a")


def test_stem_length() -> None:
    assert fileops.stem_length("main.py", False) == 4
    assert fileops.stem_length("archive.tar.gz", False) == 11
    assert fileops.stem_length(".gitignore", False) == len(".gitignore")
    assert fileops.stem_length("my.pkg", True) == len("my.pkg")


def test_create_and_rename_never_overwrite(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    fileops.create_file(f)
    with pytest.raises(FileExistsError):
        fileops.create_file(f)
    fileops.create_folder(tmp_path / "d")
    with pytest.raises(FileExistsError):
        fileops.create_folder(tmp_path / "d")
    (tmp_path / "b.txt").write_text("keep")
    with pytest.raises(FileExistsError):
        fileops.rename_path(f, tmp_path / "b.txt")
    assert (tmp_path / "b.txt").read_text() == "keep"
    fileops.rename_path(f, tmp_path / "A.txt")  # case-only rename
    assert [p.name for p in tmp_path.iterdir() if p.name.lower() == "a.txt"] == ["A.txt"]


def test_rename_onto_a_hard_link_of_itself_is_refused(tmp_path: Path) -> None:
    f = tmp_path / "a.txt"
    f.write_text("x")
    try:
        os.link(f, tmp_path / "b.txt")
    except OSError:
        pytest.skip("no hard links here")
    with pytest.raises(FileExistsError):  # one file, two names: not a case-only rename
        fileops.rename_path(f, tmp_path / "b.txt")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.txt", "b.txt"]


def test_count_tree_and_summary(tmp_path: Path) -> None:
    (tmp_path / "x" / "y").mkdir(parents=True)
    for p in ("a", "x/b", "x/y/c"):
        (tmp_path / p).write_text("")
    assert fileops.count_tree(tmp_path) == (3, 2, False)
    assert fileops.count_tree(tmp_path, limit=2)[2] is True
    assert fileops.tree_summary(3, 2, False) == "3 files and 2 folders"
    assert fileops.tree_summary(1, 0, False) == "1 file"
    assert fileops.tree_summary(0, 1, True) == "more than 1 folder"


def test_delete_permanently(tmp_path: Path) -> None:
    (tmp_path / "d" / "e").mkdir(parents=True)
    (tmp_path / "d" / "e" / "f").write_text("")
    fileops.delete_permanently(tmp_path / "d")
    (tmp_path / "g").write_text("")
    fileops.delete_permanently(tmp_path / "g")
    assert list(tmp_path.iterdir()) == []


def _kind(kind: DriveType) -> Callable[[str], DriveType]:
    return lambda _root: kind


def test_has_recycle_bin_uses_path_class(monkeypatch: pytest.MonkeyPatch) -> None:
    wsl = Path(r"\\wsl.localhost\Ubuntu\home")
    monkeypatch.setattr(fileops, "classify_path", lambda p, **_kw: "remote")
    assert not fileops.has_recycle_bin(wsl, drive_type=_kind("local"))
    monkeypatch.setattr(fileops, "classify_path", lambda p, **_kw: "local")
    assert fileops.has_recycle_bin(Path("C:/x"), drive_type=_kind("local"))


@pytest.mark.parametrize(
    ("kind", "trash"),
    [("local", True), ("removable", False), ("unknown", False), ("remote", False)],
)
def test_only_fixed_drives_have_a_recycle_bin(kind: DriveType, trash: bool) -> None:
    """A USB stick has no Recycle Bin: Windows would delete permanently (D-36)."""
    asked: list[str] = []

    def drive_type(root: str) -> DriveType:
        asked.append(root)
        return kind

    for p in (r"E:\photos\a.jpg", "e:/photos", r"\\?\E:\photos\a.jpg"):
        assert fileops.has_recycle_bin(Path(p), drive_type=drive_type) is trash
    assert set(asked) == {"E:\\"}


def test_posix_paths_have_a_trash_unless_on_a_network_fs() -> None:
    usb = Path("/media/usb/a.txt")
    assert fileops.has_recycle_bin(usb, drive_type=_kind("local"))
    assert fileops.has_recycle_bin(usb, drive_type=_kind("unknown"))
    assert not fileops.has_recycle_bin(Path("/mnt/nfs/a.txt"), drive_type=_kind("remote"))


def test_volume_guid_paths_ask_before_a_permanent_delete() -> None:
    p = Path(r"\\?\Volume{01234567-89ab-cdef-0123-456789abcdef}\a.txt")
    assert not fileops.has_recycle_bin(p, drive_type=_kind("local"))


def test_has_recycle_bin_real_classification() -> None:
    assert not fileops.has_recycle_bin(Path(r"\\wsl.localhost\Ubuntu\home\x.txt"))
    assert not fileops.has_recycle_bin(Path(r"\\server\share\x.txt"))


def test_describe_error() -> None:
    in_use = OSError(errno.EACCES, "used")
    in_use.winerror = 32  # type: ignore[attr-defined]
    assert "in use" in fileops.describe_error(in_use)
    assert fileops.describe_error(PermissionError(errno.EACCES, "x")) == "permission denied"
    assert "already exists" in fileops.describe_error(FileExistsError(errno.EEXIST, "x"))
    assert "too long" in fileops.describe_error(OSError(errno.ENAMETOOLONG, "x"))
    assert "no longer exists" in fileops.describe_error(FileNotFoundError(errno.ENOENT, "x"))


def test_save_prompt_single_many_and_capped() -> None:
    assert fileops.save_prompt(["a.py"]) == "Save changes to a.py?"
    text = fileops.save_prompt([f"f{i}" for i in range(20)])
    assert text.startswith("Save changes to 20 files?")
    assert "f14" in text and "f15" not in text and "… and 5 more" in text
    assert fileops.save_prompt(["a", "b"], verb="Before renaming, save changes to").startswith(
        "Before renaming, save changes to 2 files?"
    )


def _sharing_violation() -> OSError:
    e = OSError(errno.EACCES, "in use")
    e.winerror = 32  # type: ignore[attr-defined]
    return e


def test_retrying_transient_sharing_violations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fileops.time, "sleep", lambda s: None)
    calls = {"n": 0}

    def flaky() -> str:
        calls["n"] += 1
        if calls["n"] < 3:
            raise _sharing_violation()
        return "ok"

    assert fileops.retrying(flaky) == "ok" and calls["n"] == 3

    def missing() -> None:
        calls["n"] += 1
        raise FileNotFoundError(errno.ENOENT, "x")

    calls["n"] = 0
    with pytest.raises(FileNotFoundError):  # not transient: no retry
        fileops.retrying(missing)
    assert calls["n"] == 1

    def always() -> None:
        raise _sharing_violation()

    with pytest.raises(OSError, match="in use"):
        fileops.retrying(always, attempts=3)
