from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

import pytest

from untitled3000.core import jsonstore
from untitled3000.core.jsonstore import (
    atomic_write_bytes,
    atomic_write_json,
    atomic_write_text,
    load_json,
    remove_stale_temp_files,
)


def test_atomic_write_and_load_roundtrip(tmp_path: Path) -> None:
    f = tmp_path / "deep" / "state.json"
    atomic_write_json(f, {"a": "zażółć 😀", "n": [1, 2]})
    assert load_json(f) == {"a": "zażółć 😀", "n": [1, 2]}
    atomic_write_json(f, {"a": 2})
    assert load_json(f) == {"a": 2}
    assert [p.name for p in f.parent.iterdir()] == ["state.json"]  # no temp left behind


def test_failed_write_keeps_old_file_and_no_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "state.json"
    atomic_write_json(f, {"v": 1})

    def boom(_src: object, _dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(jsonstore.os, "replace", boom)
    with pytest.raises(OSError):
        atomic_write_json(f, {"v": 2})
    monkeypatch.undo()
    assert load_json(f) == {"v": 1}
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


def test_replace_retries_on_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = tmp_path / "x.bin"
    real = os.replace
    calls = []

    def flaky(src: str, dst: str) -> None:
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("locked by indexer")
        real(src, dst)

    monkeypatch.setattr(jsonstore.os, "replace", flaky)
    atomic_write_bytes(f, b"data")
    assert f.read_bytes() == b"data"
    assert len(calls) == 3


def test_load_json_missing_and_corrupt(tmp_path: Path) -> None:
    f = tmp_path / "s.json"
    assert load_json(f) is None
    f.write_bytes(b"\xff\xfe garbage")
    assert load_json(f) is None
    assert not f.exists()
    assert (tmp_path / "s.json.bak").exists()
    f.write_text("{]", encoding="utf-8")
    assert load_json(f) is None
    assert (tmp_path / "s.json.bak").read_text(encoding="utf-8") == "{]"  # newest backup


@pytest.mark.parametrize(
    "content",
    [b"[" * 200_000, b'{"n": ' + b"9" * 5000 + b"}"],
    ids=["nesting beyond the parser", "integer beyond the digit limit"],
)
def test_load_json_never_raises_for_hostile_content(tmp_path: Path, content: bytes) -> None:
    f = tmp_path / "s.json"
    f.write_bytes(content)
    assert load_json(f) is None
    assert (tmp_path / "s.json.bak").read_bytes() == content


def test_load_json_limits_size_and_depth_and_reports_bad_files(tmp_path: Path) -> None:
    f = tmp_path / "s.json"
    bad: list[str] = []

    def on_bad(path: Path, reason: str) -> None:
        bad.append(reason)

    f.write_text('{"a": [[[1]]]}', encoding="utf-8")
    assert load_json(f, max_bytes=100, max_depth=4, on_bad=on_bad) == {"a": [[[1]]]}
    assert load_json(f, max_depth=3, on_bad=on_bad) is None
    assert load_json(f, max_bytes=5, on_bad=on_bad) is None
    assert f.is_file()  # on_bad decides: nothing moved
    assert [r.split()[0] for r in bad] == ["nested", "larger"]
    assert jsonstore.too_deep([[]], 1) and not jsonstore.too_deep([[]], 2)
    assert not jsonstore.too_deep(5, 0)


def test_remove_stale_temp_files(tmp_path: Path) -> None:
    (tmp_path / ".state.json.abc.u3k-tmp").write_text("x", encoding="utf-8")
    (tmp_path / "keep.json").write_text("{}", encoding="utf-8")
    assert remove_stale_temp_files(tmp_path) == 1
    assert [p.name for p in tmp_path.iterdir()] == ["keep.json"]
    assert remove_stale_temp_files(tmp_path / "missing") == 0


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_app_state_is_private_user_files_keep_their_mode(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    atomic_write_json(state, {"a": 1})
    assert stat.S_IMODE(state.stat().st_mode) == 0o600
    user = tmp_path / "settings.jsonc"
    user.write_text("{}", encoding="utf-8")
    user.chmod(0o644)
    atomic_write_text(user, '{"a": 1}', user_file=True)
    assert stat.S_IMODE(user.stat().st_mode) == 0o644


def test_user_file_symlink_stays_a_link(tmp_path: Path) -> None:
    real = tmp_path / "real.jsonc"
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "settings.jsonc"
    try:
        link.symlink_to(real)
    except OSError as e:  # Windows without Developer Mode
        pytest.skip(f"cannot create symlinks here: {e}")
    atomic_write_text(link, '{"a": 1}', user_file=True)
    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == '{"a": 1}'
    atomic_write_text(link, '{"b": 2}')  # app state: the link is replaced
    assert not link.is_symlink()
    assert real.read_text(encoding="utf-8") == '{"a": 1}'
