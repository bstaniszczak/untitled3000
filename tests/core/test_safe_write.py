from __future__ import annotations

import errno
import os
import re
import stat
import sys
from pathlib import Path

import pytest

from untitled3000.core import safe_write
from untitled3000.core.safe_write import (
    TMP_SUFFIX,
    atomic_write,
    create_temp,
    in_place_fallback_ok,
)
from untitled3000.core.textfile import TextFormat, write_text_file

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")


def _symlink_or_skip(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError as e:  # Windows without Developer Mode
        pytest.skip(f"cannot create symlinks here: {e}")


def test_temp_names_are_unique_and_unpredictable(tmp_path: Path) -> None:
    names = set()
    for _ in range(20):
        fd, tmp = create_temp(tmp_path, "a.py")
        os.close(fd)
        assert tmp.parent == tmp_path
        assert tmp.name.startswith(".a.py.") and tmp.name.endswith(TMP_SUFFIX)
        names.add(tmp.name)
    assert len(names) == 20
    # the random part is 16 hex digits, not derived from the pid, and differs every time
    for n in names:
        token = n.removeprefix(".a.py.").removesuffix(TMP_SUFFIX)
        assert re.fullmatch(r"[0-9a-f]{16}", token)
        assert token != f"{os.getpid():016x}"


def test_create_temp_never_opens_an_existing_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A file (or a planted symlink) at the chosen name is never written through: the
    temp file is created exclusively and another name is tried."""
    taken = tmp_path / ".a.py.taken.u3k-tmp"
    taken.write_bytes(b"someone else's")
    names = iter([taken.name, ".a.py.free.u3k-tmp"])
    monkeypatch.setattr(safe_write, "temp_name", lambda _name: next(names))
    fd, tmp = create_temp(tmp_path, "a.py")
    os.write(fd, b"mine")
    os.close(fd)
    assert tmp.name == ".a.py.free.u3k-tmp"
    assert taken.read_bytes() == b"someone else's"


def test_create_temp_gives_up_when_no_name_is_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "x").write_bytes(b"")
    monkeypatch.setattr(safe_write, "temp_name", lambda _name: "x")
    with pytest.raises(FileExistsError):
        create_temp(tmp_path, "a")


def test_save_does_not_touch_the_old_predictable_temp_name(tmp_path: Path) -> None:
    """Before 0.6 the temp file was ``.<name>.u3k-tmp-<pid>``, opened with "wb" (B-8)."""
    target = tmp_path / "x.py"
    target.write_text("old", encoding="utf-8")
    planted = tmp_path / f".x.py.u3k-tmp-{os.getpid()}"
    planted.write_bytes(b"planted")
    write_text_file(target, "new", TextFormat())
    assert target.read_text(encoding="utf-8") == "new"
    assert planted.read_bytes() == b"planted"
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([planted.name, "x.py"])


def test_each_save_uses_its_own_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two saves of one file never share a temp file (D-19)."""
    seen: list[str] = []
    real = safe_write.temp_name

    def record(name: str) -> str:
        seen.append(real(name))
        return seen[-1]

    monkeypatch.setattr(safe_write, "temp_name", record)
    target = tmp_path / "f.txt"
    write_text_file(target, "one", TextFormat())
    write_text_file(target, "two", TextFormat())
    assert len(seen) == 2 and seen[0] != seen[1]
    assert target.read_text(encoding="utf-8") == "two"


def test_atomic_write_cleans_up_after_any_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "f.txt"
    target.write_bytes(b"original")

    def boom(_src: object, _dst: object) -> None:
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(safe_write.os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write(target, b"new")
    monkeypatch.undo()
    assert target.read_bytes() == b"original"
    assert [p.name for p in tmp_path.iterdir()] == ["f.txt"]


@posix_only
def test_new_files_get_the_umask_mode_private_ones_0600(tmp_path: Path) -> None:
    old = os.umask(0o022)
    try:
        atomic_write(tmp_path / "user.txt", b"x")
        atomic_write(tmp_path / "state.json", b"x", private=True)
    finally:
        os.umask(old)
    assert stat.S_IMODE((tmp_path / "user.txt").stat().st_mode) == 0o644
    assert stat.S_IMODE((tmp_path / "state.json").stat().st_mode) == 0o600


@posix_only
def test_existing_mode_is_kept(tmp_path: Path) -> None:
    target = tmp_path / "run.sh"
    target.write_bytes(b"old")
    target.chmod(0o750)
    atomic_write(target, b"new")
    assert stat.S_IMODE(target.stat().st_mode) == 0o750


def test_symlinked_target_stays_a_link(tmp_path: Path) -> None:
    real = tmp_path / "dotfiles" / "settings.jsonc"
    real.parent.mkdir()
    real.write_bytes(b"old")
    link = tmp_path / "settings.jsonc"
    _symlink_or_skip(link, real)
    written = atomic_write(link, b"new")
    assert link.is_symlink()
    assert real.read_bytes() == b"new"
    assert written == Path(os.path.realpath(link))
    assert not list(real.parent.glob(f"*{TMP_SUFFIX}"))


@pytest.mark.parametrize(
    ("exc", "ok"),
    [
        (PermissionError(errno.EACCES, "denied"), True),
        (OSError(errno.EPERM, "not permitted"), True),
        (OSError(errno.EXDEV, "cross-device link"), True),
        (OSError(errno.ENOSPC, "no space left"), False),
        (OSError(errno.EIO, "I/O error"), False),
        (OSError(errno.EROFS, "read-only file system"), False),
        (UnicodeEncodeError("ascii", "ż", 0, 1, "x"), False),
    ],
)
def test_in_place_fallback_only_for_permission_errors(exc: BaseException, ok: bool) -> None:
    assert in_place_fallback_ok(exc) is ok


def test_in_place_fallback_for_windows_sharing_errors() -> None:
    locked = OSError(errno.EACCES, "in use")
    setattr(locked, "winerror", 32)  # noqa: B010 - not an attribute outside Windows
    full = OSError(errno.ENOSPC, "disk full")
    setattr(full, "winerror", 112)  # noqa: B010
    assert in_place_fallback_ok(locked)
    assert not in_place_fallback_ok(full)
