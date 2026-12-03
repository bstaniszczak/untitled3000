"""``ctx.storage`` / ``ctx.project_storage`` (Plugin API 1.3.0) in the real editor, through
the built-in ``line_tools`` plugin's ``ctx``: values, limits, where the files are, their
removal on uninstall. The stores alone: ``tests/services/test_plugin_storage.py``."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump, wait_project
from untitled3000 import api

PLUGIN = "line_tools"


@pytest.fixture
def host(u3k: Any) -> Any:
    h = u3k.app.plugins
    h.start(defer=False)
    yield h
    h.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


@pytest.fixture
def rt(host: Any) -> Any:
    assert host.activate(PLUGIN)
    return host.records[PLUGIN].runtime


def _done(pending: api.Pending[Any], timeout: float = 10.0) -> Any:
    assert pump(lambda: pending.done, timeout=timeout)
    return pending.result()


# == storage ====================================================================================
def test_storage_round_trip_and_files(u3k: Any, host: Any, rt: Any, tmp_path: Path) -> None:
    store = rt.storage
    assert isinstance(store, api.Storage) and rt.storage is store
    store.set("recent", ["a", "b"])
    store.set("count", 2)
    value = store.get("recent")
    value.append("changed")  # a copy
    assert store.get("recent") == ["a", "b"] and store.keys() == ["count", "recent"]
    assert store.delete("count") and not store.delete("count")
    assert store.get("count", 0) == 0
    with pytest.raises(TypeError):
        store.set("x", object())
    with pytest.raises(ValueError):
        store.set("big", "x" * (api.MAX_STORAGE_BYTES + 1))
    host.storages.flush()
    file = u3k.app.paths.data_dir / "plugin-storage" / f"{PLUGIN}.json"
    assert json.loads(file.read_text(encoding="utf-8")) == {
        "version": 1,
        "items": {"recent": ["a", "b"]},
    }
    # per project: none without a project; in an untrusted folder with the project's session
    # in the user data folder, not in the project (trusted folders: tests/services)
    assert rt.project_storage is None
    root = tmp_path / "proj"
    root.mkdir()
    u3k.app.trust.store.untrust(root)  # the fixture trusts tmp_path
    u3k.open_folder(root)
    wait_project(u3k)
    project = rt.project_storage
    assert project is not None and project is rt.project_storage_for(root)
    project.set("db", "prod")
    host.storages.flush()
    files = list(u3k.app.paths.sessions_dir.glob(f"*/plugin-storage/{PLUGIN}.json"))
    assert len(files) == 1 and not list(root.rglob(f"{PLUGIN}.json"))  # untrusted folder
    # uninstall: the files go
    host.storages.remove_plugin(PLUGIN).result(10)
    assert not file.exists() and not files[0].exists()
