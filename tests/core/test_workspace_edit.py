"""Applying a WorkspaceEdit safely (core/workspace_edit.py): grouping, policy, disk part."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import workspace_edit as W
from untitled3000.core.text_edits import plan_workspace_edit
from untitled3000.core.uris import path_to_uri


def r(sl: int, sc: int, el: int, ec: int) -> dict[str, Any]:
    return {"start": {"line": sl, "character": sc}, "end": {"line": el, "character": ec}}


def edit(
    path: Path, *edits: tuple[dict[str, Any], str], version: int | None = None
) -> dict[str, Any]:
    return {
        "textDocument": {"uri": path_to_uri(path), "version": version},
        "edits": [{"range": rng, "newText": t} for rng, t in edits],
    }


def targets(*changes: dict[str, Any]) -> list[W.FileTarget]:
    return W.file_targets(plan_workspace_edit({"documentChanges": list(changes)}))


def test_targets_group_edits_per_file_in_order(tmp_path: Path) -> None:
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    second_a = edit(a, (r(0, 0, 0, 0), "z"))
    if os.name == "nt":  # another spelling of the same file (servers' URIs vary)
        second_a["textDocument"]["uri"] = path_to_uri(a).replace("file:///", "file:///").lower()
    ts = targets(edit(a, (r(0, 0, 0, 1), "x"), version=3), edit(b, (r(0, 0, 0, 0), "y")), second_a)
    assert [t.path.name.lower() for t in ts] == ["a.py", "b.py"]
    assert len(ts[0].batches) == 2 and ts[0].versions == (3, None)
    assert ts[0].batches[1][0].new_text == "z"


def test_file_operations_and_foreign_uris_are_refused(tmp_path: Path) -> None:
    with pytest.raises(W.EditRefused, match="not supported"):
        targets({"kind": "create", "uri": path_to_uri(tmp_path / "n.py")})
    with pytest.raises(W.EditRefused, match="unsupported URI"):
        W.file_targets(plan_workspace_edit({"changes": {"untitled:1": []}}))


def test_prepare_keeps_encoding_bom_and_line_endings(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    a.write_bytes(b"\xef\xbb\xbfx = 1\r\ny = 2\r\n")
    ts = targets(edit(a, (r(1, 0, 1, 1), "zz")), edit(a, (r(0, 0, 0, 1), "xx")))
    [d] = W.prepare_disk_edits(ts)
    assert d.new_data == b"\xef\xbb\xbfxx = 1\r\nzz = 2\r\n"
    assert a.read_bytes() == d.original  # nothing written yet
    W.write_disk_edits([d])
    assert a.read_bytes() == d.new_data


def test_prepare_refuses_what_it_cannot_write_back(tmp_path: Path) -> None:
    lossy = tmp_path / "lossy.txt"
    lossy.write_bytes(b"caf\xe9\n")  # not UTF-8: the fallback decode replaces the byte
    with pytest.raises(W.EditRefused, match="encoding"):
        W.prepare_disk_edits(targets(edit(lossy, (r(0, 0, 0, 0), "x"))), fallback_encoding="utf-8")
    binary = tmp_path / "b.bin"
    binary.write_bytes(b"\x00\x01")
    with pytest.raises(W.EditRefused, match="not a text file"):
        W.prepare_disk_edits(targets(edit(binary, (r(0, 0, 0, 0), "x"))))
    ok = tmp_path / "ok.py"
    ok.write_bytes(b"abc\n")
    overlapping = edit(ok, (r(0, 0, 0, 2), "x"), (r(0, 1, 0, 3), "y"))
    with pytest.raises(W.EditRefused, match="overlap"):
        W.prepare_disk_edits(targets(overlapping))
    assert ok.read_bytes() == b"abc\n" and lossy.read_bytes() == b"caf\xe9\n"


def test_a_failed_write_restores_the_files_written_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = tmp_path / "a.py", tmp_path / "b.py", tmp_path / "c.py"
    for p in (a, b, c):
        p.write_bytes(b"old\n")
    ts = targets(*(edit(p, (r(0, 0, 0, 3), "new")) for p in (a, b, c)))
    disk = W.prepare_disk_edits(ts)
    real = W.write_bytes_file

    def flaky(path: Path, data: bytes, **kw: Any) -> os.stat_result:
        if path == c and data == b"new\n":
            raise PermissionError(13, "Access is denied", str(path))
        return real(path, data, **kw)

    monkeypatch.setattr(W, "write_bytes_file", flaky)
    with pytest.raises(W.EditRefused, match=r"c\.py") as info:
        W.write_disk_edits(disk)
    assert "restored" in str(info.value)
    assert [p.read_bytes() for p in (a, b, c)] == [b"old\n"] * 3


def test_a_file_changed_since_it_was_read_is_not_overwritten(tmp_path: Path) -> None:
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    a.write_bytes(b"old\n")
    b.write_bytes(b"old\n")
    disk = W.prepare_disk_edits(
        targets(edit(a, (r(0, 0, 0, 3), "new")), edit(b, (r(0, 0, 0, 3), "new")))
    )
    b.write_bytes(b"someone else's text\n")
    with pytest.raises(W.EditRefused, match="changed on disk"):
        W.write_disk_edits(disk)
    assert a.read_bytes() == b"old\n" and b.read_bytes() == b"someone else's text\n"
