from __future__ import annotations

import hashlib
from pathlib import Path

from untitled3000.core import mpy_sync
from untitled3000.core.mpy_sync import RemoteFile, make_plan, make_rules, scan_local


def _tree(root: Path, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)


def test_scan_local_honours_ignore_rules(tmp_path: Path) -> None:
    _tree(
        tmp_path,
        {
            "main.py": b"1",
            "lib/a.py": b"22",
            "lib/__pycache__/a.cpython-312.pyc": b"x",
            "build/out.bin": b"x",
            "notes.md": b"x",
            ".gitignore": b"build/\n",
            "typings/machine.pyi": b"x",
            "zażółć.py": b"pl",
        },
    )
    rules = make_rules(tmp_path, ["*.md", "typings/"])
    local = scan_local(tmp_path, rules)
    assert sorted(local) == [".gitignore", "lib/a.py", "main.py", "zażółć.py"]
    assert local["lib/a.py"].size == 2
    assert local["lib/a.py"].path == tmp_path / "lib" / "a.py"
    no_rules = scan_local(tmp_path)
    assert "build/out.bin" in no_rules


def _local(tmp_path: Path, files: dict[str, bytes]) -> dict[str, mpy_sync.LocalFile]:
    _tree(tmp_path, files)
    return scan_local(tmp_path)


def test_plan_new_changed_unchanged_remote_only(tmp_path: Path) -> None:
    local = _local(
        tmp_path,
        {"new.py": b"n", "same.py": b"same", "size.py": b"longer", "hash.py": b"abcd"},
    )
    remote = {
        "same.py": RemoteFile("same.py", 4),
        "size.py": RemoteFile("size.py", 3),
        "hash.py": RemoteFile("hash.py", 4),
        "old.py": RemoteFile("old.py", 9),
    }
    assert mpy_sync.files_to_hash(local, remote) == ["hash.py", "same.py"]
    hashes = {
        "same.py": hashlib.sha256(b"same").digest(),
        "hash.py": hashlib.sha256(b"ABCD").digest(),
    }
    plan = make_plan(local, remote, local_root=tmp_path, remote_hashes=hashes)
    by = {i.rel: (i.action, i.reason) for i in plan.items}
    assert by == {
        "new.py": ("upload", mpy_sync.NEW),
        "same.py": ("unchanged", mpy_sync.SAME_CONTENT),
        "size.py": ("upload", mpy_sync.SIZE_DIFFERS),
        "hash.py": ("upload", mpy_sync.CONTENT_DIFFERS),
        "old.py": ("keep", mpy_sync.ONLY_ON_DEVICE),
    }
    assert plan.compare == "sha256"
    assert [i.device_path for i in plan.uploads] == ["/hash.py", "/new.py", "/size.py"]
    assert plan.upload_bytes == 4 + 1 + 6
    assert not plan.is_noop
    assert plan.summary() == "3 to upload (11 B), 1 unchanged, 1 only on the board"


def test_plan_delete_remote_and_excludes(tmp_path: Path) -> None:
    local = _local(tmp_path, {"main.py": b"x"})
    remote = {
        "main.py": RemoteFile("main.py", 1),
        "gone.py": RemoteFile("gone.py", 1),
        "data/log.txt": RemoteFile("data/log.txt", 100),
    }
    plan = make_plan(
        local,
        remote,
        local_root=tmp_path,
        remote_hashes={"main.py": hashlib.sha256(b"x").digest()},
        delete_remote=True,
        is_excluded=lambda rel: rel.startswith("data/"),
    )
    assert [(i.rel, i.action) for i in plan.items] == [
        ("gone.py", "delete"),
        ("main.py", "unchanged"),
    ]
    assert plan.excluded_remote == ("data/log.txt",)
    assert plan.deletes[0].device_path == "/gone.py"
    assert "1 to delete" in plan.summary()


def test_plan_without_hashlib_compares_sizes(tmp_path: Path) -> None:
    local = _local(tmp_path, {"a.py": b"aa", "b.py": b"b"})
    remote = {"a.py": RemoteFile("a.py", 2), "b.py": RemoteFile("b.py", 5)}
    plan = make_plan(local, remote, local_root=tmp_path, remote_hashes=None)
    assert plan.compare == "size"
    by = {i.rel: (i.action, i.reason) for i in plan.items}
    assert by["a.py"] == ("unchanged", mpy_sync.SAME_SIZE_UNVERIFIED)
    assert by["b.py"] == ("upload", mpy_sync.SIZE_DIFFERS)
    assert plan.summary().endswith("(compared by size only)")


def test_plan_force_mkdirs_and_device_root(tmp_path: Path) -> None:
    local = _local(tmp_path, {"a.py": b"a", "lib/x/y.py": b"y", "lib/z.py": b"z"})
    remote = {"a.py": RemoteFile("a.py", 1)}
    plan = make_plan(
        local,
        remote,
        local_root=tmp_path,
        device_root="/app",
        remote_dirs={"lib"},
        remote_hashes={"a.py": hashlib.sha256(b"a").digest()},
        force=True,
    )
    assert [i.reason for i in plan.uploads] == [mpy_sync.FORCED, mpy_sync.NEW, mpy_sync.NEW]
    assert plan.mkdirs == ("/app/lib/x",)
    assert plan.uploads[1].device_path == "/app/lib/x/y.py"
    missing_root = make_plan(
        local, {}, local_root=tmp_path, device_root="/app/fw", root_exists=False
    )
    assert missing_root.mkdirs[:2] == ("/app", "/app/fw")
    assert "/app/fw/lib" in missing_root.mkdirs and "/app/fw/lib/x" in missing_root.mkdirs


def test_plan_conflicts_and_noop(tmp_path: Path) -> None:
    local = _local(tmp_path, {"lib": b"file named lib", "cfg/x.py": b"x"})
    plan = make_plan(
        local,
        {"cfg": RemoteFile("cfg", 3)},
        local_root=tmp_path,
        remote_dirs={"lib"},
        remote_hashes={},
    )
    assert {i.rel: i.reason for i in plan.conflicts} == {
        "lib": mpy_sync.DIR_ON_DEVICE,
        "cfg/x.py": mpy_sync.FILE_ON_DEVICE,
    }
    assert plan.is_noop
    empty = make_plan({}, {}, local_root=tmp_path, remote_hashes={})
    assert empty.summary() == "nothing to sync"


def test_human_size() -> None:
    assert mpy_sync.human_size(5) == "5 B"
    assert mpy_sync.human_size(2048) == "2.0 KB"
    assert mpy_sync.human_size(3 * 1024 * 1024) == "3.0 MB"
