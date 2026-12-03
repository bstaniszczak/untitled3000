"""Plugins' storage (``services/plugin_storage.py``, Plugin API 1.3.0) without windows: read
once, writes in the background (coalesced, never overtaking), atomic files, removal on
uninstall."""

from __future__ import annotations

import concurrent.futures
import json
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from untitled3000.core.async_bridge import AsyncRuntime
from untitled3000.core.paths import normalize_path
from untitled3000.core.plugin_host import MAX_STORAGE_BYTES
from untitled3000.core.project_state import LocalState
from untitled3000.services.plugin_storage import PluginStorages, PluginStore


class Later:
    """A ``submit`` that runs the jobs when the test says so."""

    def __init__(self) -> None:
        self.jobs: list[tuple[Callable[[], None], concurrent.futures.Future[None]]] = []

    def __call__(self, fn: Callable[[], None]) -> concurrent.futures.Future[None]:
        fut: concurrent.futures.Future[None] = concurrent.futures.Future()
        self.jobs.append((fn, fut))
        return fut

    def run(self) -> None:
        while self.jobs:
            fn, fut = self.jobs.pop(0)
            fn()
            fut.set_result(None)


def _items(file: Path) -> dict[str, object]:
    return json.loads(file.read_text(encoding="utf-8"))["items"]


def test_store_reads_once_and_writes_the_newest_once(tmp_path: Path) -> None:
    file = tmp_path / "s" / "p.json"
    file.parent.mkdir()
    file.write_text('{"version":1,"items":{"a":1}}', encoding="utf-8")
    later = Later()
    store = PluginStore(file, submit=later)
    assert store.get("a") == 1
    file.write_text('{"version":1,"items":{"a":99}}', encoding="utf-8")
    assert store.get("a") == 1  # kept in memory
    store.set("b", [1])
    store.set("c", {"x": None})
    assert store.delete("a")
    assert len(later.jobs) == 1  # one write in flight for three changes
    later.run()
    assert _items(file) == {"b": [1], "c": {"x": None}}
    assert not list(file.parent.glob("*.u3k-tmp"))


def test_store_limits_and_copies(tmp_path: Path) -> None:
    store = PluginStore(tmp_path / "p.json")
    with pytest.raises(TypeError):
        store.set(1, "x")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        store.set("", "x")
    with pytest.raises(TypeError):
        store.set("x", float("nan"))
    store.set("a", "x" * (MAX_STORAGE_BYTES // 2))
    with pytest.raises(ValueError):
        store.set("b", "y" * (MAX_STORAGE_BYTES // 2))  # together too large: nothing changes
    assert store.keys() == ["a"]
    value = {"list": [1]}
    store.set("v", value)
    value["list"].append(2)
    assert store.get("v") == {"list": [1]}


def test_corrupt_file_is_kept_aside(tmp_path: Path) -> None:
    file = tmp_path / "p.json"
    file.write_text("{not json", encoding="utf-8")
    store = PluginStore(file)
    assert store.keys() == []
    assert (tmp_path / "p.json.bak").read_text(encoding="utf-8") == "{not json"
    store.set("a", 1)
    assert _items(file) == {"a": 1}


def test_writes_from_threads_never_lose_the_last_change(tmp_path: Path) -> None:
    rt = AsyncRuntime().start()
    try:
        file = tmp_path / "p.json"
        store = PluginStore(file, submit=rt.run_blocking)
        threads = [
            threading.Thread(target=lambda i=i: [store.set(f"k{i}", n) for n in range(50)])
            for i in range(4)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        store.flush(10)
        store.flush(10)
        assert _items(file) == {f"k{i}": 49 for i in range(4)}
    finally:
        rt.shutdown()


def test_storages_share_stores_and_remove_a_plugin(tmp_path: Path) -> None:
    data, sessions = tmp_path / "data", tmp_path / "data" / "sessions"
    storages = PluginStorages(data, sessions)
    a = storages.global_store("demo")
    assert storages.global_store("demo") is a
    root = tmp_path / "proj"
    p = storages.project_store("demo", root)
    assert storages.project_store("demo", tmp_path / "proj" / ".") is p
    other = storages.global_store("other")
    a.set("x", 1)
    p.set("y", 2)
    other.set("z", 3)
    assert storages.global_file("demo").is_file()
    assert storages.project_file("demo", root).is_file()
    assert storages.project_file("demo", root).parent.parent.parent == sessions
    storages.remove_plugin("demo").result(5)
    assert not storages.global_file("demo").exists()
    assert not storages.project_file("demo", root).exists()
    assert storages.global_file("other").is_file()
    a.set("x", 2)  # a removed store writes nothing any more
    assert not storages.global_file("demo").exists()
    assert storages.global_store("demo") is not a


def test_a_lone_surrogate_does_not_empty_the_store(tmp_path: Path) -> None:
    file = tmp_path / "p.json"
    store = PluginStore(file)
    store.set("odd", "x\ud800y")  # a lone surrogate (e.g. from a broken file name)
    store.set("keep", [1, 2])
    store.flush()
    again = PluginStore(file)
    assert again.get("keep") == [1, 2] and again.get("odd") == "x\ud800y"
    assert not list(tmp_path.glob("*.bak"))  # read fine, not set aside as corrupt


def test_a_failed_write_is_not_taken_for_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.services import plugin_storage

    real = plugin_storage.atomic_write_bytes
    fail = [True]

    def flaky(path: Path, data: bytes) -> None:
        if fail[0]:
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(plugin_storage, "atomic_write_bytes", flaky)
    file = tmp_path / "p.json"
    store = PluginStore(file)
    store.set("a", 1)
    assert not file.exists() and "No space left" in store.error
    fail[0] = False
    store.flush()  # the editor exits (or the next change): written again
    assert _items(file) == {"a": 1} and store.error == ""


# --- per-project stores in .untitled/local (trusted folders) -----------------------------------


def _local(tmp_path: Path, trusted: bool = True) -> LocalState:
    return LocalState(
        tmp_path / "data", is_trusted=lambda _r: trusted, path_class=lambda _p: "local"
    )


def _storages(tmp_path: Path, local: LocalState | None) -> PluginStorages:
    data = tmp_path / "data"
    return PluginStorages(data, data / "sessions", local=local)


def test_a_trusted_projects_store_lives_in_its_local_folder(tmp_path: Path) -> None:
    root = normalize_path(tmp_path / "proj")
    root.mkdir()
    storages = _storages(tmp_path, _local(tmp_path))
    store = storages.project_store("demo", root)
    store.set("k", 1)
    file = root / ".untitled" / "local" / "plugin-storage" / "demo.json"
    assert storages.project_file("demo", root) == file
    assert _items(file) == {"k": 1}
    assert (root / ".untitled" / "local" / ".gitignore").is_file()
    assert not storages.data_project_file("demo", root).exists()


def test_an_untrusted_project_keeps_the_data_folder_copy(tmp_path: Path) -> None:
    # a repository may ship .untitled/local/plugin-storage/<p>.json: plugins never read it
    root = normalize_path(tmp_path / "proj")
    planted = root / ".untitled" / "local" / "plugin-storage" / "demo.json"
    planted.parent.mkdir(parents=True)
    planted.write_text('{"version":1,"items":{"cmd":"evil"}}', encoding="utf-8")
    storages = _storages(tmp_path, _local(tmp_path, trusted=False))
    store = storages.project_store("demo", root)
    assert store.get("cmd") is None
    store.set("k", 2)
    assert _items(storages.data_project_file("demo", root)) == {"k": 2}
    assert _items(planted) == {"cmd": "evil"}  # never written either


def test_an_old_data_copy_is_read_then_moved_by_the_first_write(tmp_path: Path) -> None:
    root = normalize_path(tmp_path / "proj")
    root.mkdir()
    old = _storages(tmp_path, None)  # an editor before this change
    old.project_store("demo", root).set("k", "old")
    old_file = old.project_file("demo", root)
    storages = _storages(tmp_path, _local(tmp_path))
    store = storages.project_store("demo", root)
    assert store.get("k") == "old"  # read from the data folder
    assert old_file.is_file()  # reading alone moves nothing
    store.set("n", 1)
    assert _items(storages.project_file("demo", root)) == {"k": "old", "n": 1}
    assert not old_file.exists()


def test_a_failed_project_write_falls_back_to_the_data_folder(tmp_path: Path) -> None:
    root = normalize_path(tmp_path / "proj")
    root.mkdir()
    (root / ".untitled").write_text("a file: the folder cannot be made", encoding="utf-8")
    local = _local(tmp_path)
    storages = _storages(tmp_path, local)
    store = storages.project_store("demo", root)
    store.set("k", 1)
    store.flush()
    assert store.error == ""
    assert _items(storages.data_project_file("demo", root)) == {"k": 1}
    assert local.storage_file(root, "demo") is None  # the rest of the run: data folder
    store.set("k", 2)
    assert _items(storages.data_project_file("demo", root)) == {"k": 2}
    assert storages.project_store("demo", root) is store  # one store per plugin and project


_HOSTILE_STORES = {
    "deep": b"[" * 200_000,  # RecursionError in the parser
    "deep but parsable": b'{"version":1,"items":{"a":' + b"[" * 5000 + b"]" * 5000 + b"}}",
    "huge int": b'{"version":1,"items":{"a":' + b"1" * 5000 + b"}}",  # int digit limit
}


@pytest.mark.parametrize("content", _HOSTILE_STORES.values(), ids=_HOSTILE_STORES.keys())
def test_a_hostile_project_store_file_never_raises(tmp_path: Path, content: bytes) -> None:
    root = normalize_path(tmp_path / "proj")
    planted = root / ".untitled" / "local" / "plugin-storage" / "demo.json"
    planted.parent.mkdir(parents=True)
    planted.write_bytes(content)  # trusted folder: e.g. force-added, pulled
    store = _storages(tmp_path, _local(tmp_path)).project_store("demo", root)
    assert store.keys() == [] and store.get("a") is None
    store.set("k", 1)
    assert _items(planted) == {"k": 1}


def test_an_oversized_store_file_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.services import plugin_storage

    monkeypatch.setattr(plugin_storage, "MAX_FILE_BYTES", 64)
    file = tmp_path / "p.json"
    file.write_text('{"version":1,"items":{"a":"' + "x" * 100 + '"}}', encoding="utf-8")
    store = PluginStore(file)
    assert store.keys() == []
    assert (tmp_path / "p.json.bak").is_file()  # kept aside, not lost


@pytest.mark.parametrize(
    "linked", [".untitled", ".untitled/local", ".untitled/local/plugin-storage"]
)
def test_a_linked_storage_folder_is_never_used(tmp_path: Path, linked: str) -> None:
    from untitled3000 import platform

    root = normalize_path(tmp_path / "proj")
    victim = tmp_path / "victim"
    victim.mkdir()
    (root / linked).parent.mkdir(parents=True)
    try:
        platform.make_directory_link(victim, root / linked)
    except OSError as e:  # pragma: no cover - a file system without links
        pytest.skip(f"cannot make a link: {e}")
    storages = _storages(tmp_path, _local(tmp_path))  # trusted
    store = storages.project_store("demo", root)
    store.set("k", 1)
    store.flush()
    assert list(victim.rglob("*")) == []  # nothing read or written behind the link
    assert _items(storages.data_project_file("demo", root)) == {"k": 1}


def test_a_folder_linked_after_the_store_was_made_is_not_written(tmp_path: Path) -> None:
    from untitled3000 import platform

    root = normalize_path(tmp_path / "proj")
    root.mkdir()
    local = _local(tmp_path)
    store = _storages(tmp_path, local).project_store("demo", root)
    store.get("k")  # in the project (nothing there yet)
    victim = tmp_path / "victim"
    victim.mkdir()
    try:
        platform.make_directory_link(victim, root / ".untitled")  # e.g. a git checkout
    except OSError as e:  # pragma: no cover
        pytest.skip(f"cannot make a link: {e}")
    store.set("k", 1)
    store.flush()
    assert list(victim.rglob("*")) == []
    assert store.file == _storages(tmp_path, None).data_project_file("demo", root)


def test_uninstall_removes_the_project_files_used_in_this_run(tmp_path: Path) -> None:
    root = normalize_path(tmp_path / "proj")
    root.mkdir()
    storages = _storages(tmp_path, _local(tmp_path))
    storages.project_store("demo", root).set("k", 1)
    file = storages.project_file("demo", root)
    assert file.is_file()
    storages.remove_plugin("demo").result(5)
    assert not file.exists()
