"""Applying a WorkspaceEdit safely (core/workspace_edit.py): grouping, policy, disk part."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from untitled3000.core import workspace_edit as W
from untitled3000.core.paths import path_key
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


def test_policy(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    inside, outside = root / "a.py", tmp_path / "elsewhere.py"
    ts = targets(edit(inside, (r(0, 0, 0, 0), "x")), edit(outside, (r(0, 0, 0, 0), "y")))
    # a closed file outside the project: never, whoever asks
    for origin in ("user", "server"):
        reason = W.refusal(ts, [], root, origin=origin, trusted=True)  # type: ignore[arg-type]
        assert reason is not None and "outside the project" in reason
    # … unless it is open in a tab (edited there, undoable)
    assert W.refusal(ts, [path_key(outside)], root, origin="user", trusted=False) is None
    # the server writes on disk only in a trusted folder; the user's own rename always
    only_inside = ts[:1]
    assert W.refusal(only_inside, [], root, origin="user", trusted=False) is None
    reason = W.refusal(only_inside, [], root, origin="server", trusted=False)
    assert reason is not None and "not trusted" in reason
    assert W.refusal(only_inside, [], root, origin="server", trusted=True) is None
    assert W.refusal(only_inside, [path_key(inside)], root, origin="server", trusted=False) is None
    assert W.refusal(only_inside, [], None, origin="user", trusted=True) is not None
    # "proj2" is not inside "proj"
    sibling = targets(edit(tmp_path / "proj2" / "a.py", (r(0, 0, 0, 0), "x")))
    assert W.refusal(sibling, [], root, origin="user", trusted=True) is not None


def test_confirmation(tmp_path: Path) -> None:
    one = [edit(tmp_path / "a.py", (r(0, 0, 0, 0), "x"))]
    two = [*one, edit(tmp_path / "b.py", (r(0, 0, 0, 0), "y"))]
    for changes, origin, ask in (
        (one, "server", False),
        (two, "server", True),
        (two, "user", True),  # a rename of several files asks too (Marcin 2026-12-01)
    ):
        plan = plan_workspace_edit({"documentChanges": changes})
        assert W.needs_confirmation(plan, W.file_targets(plan), origin) is ask  # type: ignore[arg-type]
    plan = plan_workspace_edit(
        {
            "documentChanges": one,
            "changeAnnotations": {"x": {"label": "Rename", "needsConfirmation": True}},
        }
    )
    assert W.needs_confirmation(plan, W.file_targets(plan), "user")


def test_prepare_keeps_encoding_bom_and_line_endings(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    a.write_bytes(b"\xef\xbb\xbfx = 1\r\ny = 2\r\n")
    ts = targets(edit(a, (r(1, 0, 1, 1), "zz")), edit(a, (r(0, 0, 0, 1), "xx")))
    [d] = W.prepare_disk_edits(ts, tmp_path)
    assert d.new_data == b"\xef\xbb\xbfxx = 1\r\nzz = 2\r\n"
    assert a.read_bytes() == d.original  # nothing written yet
    W.write_disk_edits([d])
    assert a.read_bytes() == d.new_data


def test_prepare_refuses_what_it_cannot_write_back(tmp_path: Path) -> None:
    lossy = tmp_path / "lossy.txt"
    lossy.write_bytes(b"caf\xe9\n")  # not UTF-8: the fallback decode replaces the byte
    with pytest.raises(W.EditRefused, match="encoding"):
        W.prepare_disk_edits(
            targets(edit(lossy, (r(0, 0, 0, 0), "x"))), tmp_path, fallback_encoding="utf-8"
        )
    binary = tmp_path / "b.bin"
    binary.write_bytes(b"\x00\x01")
    with pytest.raises(W.EditRefused, match="not a text file"):
        W.prepare_disk_edits(targets(edit(binary, (r(0, 0, 0, 0), "x"))), tmp_path)
    ok = tmp_path / "ok.py"
    ok.write_bytes(b"abc\n")
    overlapping = edit(ok, (r(0, 0, 0, 2), "x"), (r(0, 1, 0, 3), "y"))
    with pytest.raises(W.EditRefused, match="overlap"):
        W.prepare_disk_edits(targets(overlapping), tmp_path)
    assert ok.read_bytes() == b"abc\n" and lossy.read_bytes() == b"caf\xe9\n"


def test_prepare_refuses_a_link_out_of_the_project(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"keep\n")
    link = root / "link.txt"
    try:
        link.symlink_to(secret)
    except OSError:
        pytest.skip("symlinks are not available")
    with pytest.raises(W.EditRefused, match="outside the project"):
        W.prepare_disk_edits(targets(edit(link, (r(0, 0, 0, 0), "x"))), root)
    assert secret.read_bytes() == b"keep\n"


def test_a_failed_write_restores_the_files_written_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, c = tmp_path / "a.py", tmp_path / "b.py", tmp_path / "c.py"
    for p in (a, b, c):
        p.write_bytes(b"old\n")
    ts = targets(*(edit(p, (r(0, 0, 0, 3), "new")) for p in (a, b, c)))
    disk = W.prepare_disk_edits(ts, tmp_path)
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
        targets(edit(a, (r(0, 0, 0, 3), "new")), edit(b, (r(0, 0, 0, 3), "new"))), tmp_path
    )
    b.write_bytes(b"someone else's text\n")
    with pytest.raises(W.EditRefused, match="changed on disk"):
        W.write_disk_edits(disk)
    assert a.read_bytes() == b"old\n" and b.read_bytes() == b"someone else's text\n"


def test_apply_target_applies_batches_in_order(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    (t,) = targets(
        edit(a, (r(0, 0, 0, 3), "abcd")),
        edit(a, (r(0, 4, 0, 4), "!")),  # refers to the text the first batch produced
    )
    assert W.apply_target("foo\r\nx\r\n", t) == "abcd!\r\nx\r\n"
    (bad,) = targets(edit(a, (r(0, 0, 0, 3), "x"), (r(0, 2, 0, 3), "y")))
    with pytest.raises(ValueError, match="overlap"):
        W.apply_target("abcdef", bad)


def test_read_closed_texts_and_freshness(tmp_path: Path) -> None:
    a = tmp_path / "a.py"
    a.write_bytes("zażółć\r\nx\r\n".encode())
    ts = targets(edit(a, (r(0, 0, 0, 1), "Z")))
    snap = W.read_closed_texts(ts, tmp_path)[ts[0].key]
    assert snap.text == "zażółć\r\nx\r\n" and snap.size == a.stat().st_size
    assert W.closed_unchanged(snap)
    os.utime(
        a, ns=(snap.mtime_ns + 5_000_000_000, snap.mtime_ns + 5_000_000_000)
    )  # a touch is not a change
    assert W.closed_unchanged(snap)
    a.write_bytes("zażółć\r\ny\r\n".encode())  # same size, other bytes
    os.utime(a, ns=(snap.mtime_ns + 9_000_000_000, snap.mtime_ns + 9_000_000_000))
    assert not W.closed_unchanged(snap)
    a.unlink()
    assert not W.closed_unchanged(snap)


def test_prepare_refuses_bytes_other_than_the_previewed_ones(tmp_path: Path) -> None:
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    a.write_bytes(b"old\n")
    b.write_bytes(b"old\n")
    ts = targets(edit(a, (r(0, 0, 0, 3), "new")), edit(b, (r(0, 0, 0, 3), "new")))
    snaps = W.read_closed_texts(ts, tmp_path)  # the preview reads …
    digests = {k: s.digest for k, s in snaps.items()}
    assert len(W.prepare_disk_edits(ts, tmp_path, expected=digests)) == 2  # … the write agrees
    b.write_bytes(b"old\n")  # a touch only: same bytes, still fine
    assert W.prepare_disk_edits(ts, tmp_path, expected=digests)
    b.write_bytes(b"xyz\n")  # changed between the check and the write (same size)
    with pytest.raises(W.EditRefused, match=r"b\.py: the file changed"):
        W.prepare_disk_edits(ts, tmp_path, expected=digests)
    assert a.read_bytes() == b"old\n"  # prepare writes nothing
    assert W.prepare_disk_edits(ts, tmp_path)  # without digests: as before


def test_write_checks_the_expected_hash_and_restore_spares_foreign_bytes(tmp_path: Path) -> None:
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    a.write_bytes(b"old\n")
    b.write_bytes(b"old\n")
    ts = targets(edit(a, (r(0, 0, 0, 3), "new")), edit(b, (r(0, 0, 0, 3), "new")))
    disk = W.prepare_disk_edits(ts, tmp_path)
    assert all(e.expected_hash is not None for e in disk)
    b.write_bytes(b"new\n")  # same size, other bytes, mtime may even be the same
    os.utime(b, ns=(disk[1].mtime_ns, disk[1].mtime_ns))
    with pytest.raises(W.EditRefused, match="changed on disk meanwhile"):
        W.write_disk_edits(disk)
    assert a.read_bytes() == b"old\n"  # nothing written, a was never touched
    # restore: only a file that still holds the bytes just written
    a.write_bytes(b"new\n")
    b.write_bytes(b"someone else\n")
    report = W.restore_disk_edits(disk)
    assert report.changed == (b,) and report.failed == ()
    assert a.read_bytes() == b"old\n" and b.read_bytes() == b"someone else\n"
    assert "left as they are, changed by someone else since: b.py" in report.describe()
    assert "could not restore" not in report.describe()  # its own wording, not an I/O error


def test_restore_reports_a_vanished_file_as_failed(tmp_path: Path) -> None:
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    a.write_bytes(b"old\n")
    b.write_bytes(b"old\n")
    disk = W.prepare_disk_edits(
        targets(edit(a, (r(0, 0, 0, 3), "new")), edit(b, (r(0, 0, 0, 3), "new"))), tmp_path
    )
    a.write_bytes(b"new\n")
    b.unlink()
    report = W.restore_disk_edits(disk)
    assert report.failed == (b,) and report.changed == ()
    assert report.describe() == "could not restore b.py" and bool(report)
    assert a.read_bytes() == b"old\n"
    assert not W.RestoreReport() and W.RestoreReport().describe() == ""


def test_a_failed_write_says_which_restore_problem_it_has(tmp_path: Path) -> None:
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    a.write_bytes(b"old\n")
    b.write_bytes(b"old\n")
    disk = W.prepare_disk_edits(
        targets(edit(a, (r(0, 0, 0, 3), "new")), edit(b, (r(0, 0, 0, 3), "new"))), tmp_path
    )
    b.write_bytes(b"xyz\n")  # b changed after the read: the write of b is refused …
    os.utime(b, ns=(disk[1].mtime_ns + 1, disk[1].mtime_ns + 1))
    a_after = disk[0].new_data  # … a was written first and is restored
    with pytest.raises(W.EditRefused) as info:
        W.write_disk_edits(disk)
    assert "changed on disk meanwhile" in str(info.value)
    assert "restored" in str(info.value) and a.read_bytes() == b"old\n"
    assert a_after == b"new\n"


def test_read_closed_texts_refuses_binary(tmp_path: Path) -> None:
    a = tmp_path / "a.bin"
    a.write_bytes(b"\x00\x01\x02")
    with pytest.raises(W.EditRefused, match="not a text file"):
        W.read_closed_texts(targets(edit(a, (r(0, 0, 0, 0), "x"))), tmp_path)
