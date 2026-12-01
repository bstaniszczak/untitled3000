"""PLUG.10: uninstalling a plugin whose folder cannot be deleted completely: nothing of it runs
while it is being deleted; afterwards it is shown as broken (read again from what is left),
not half removed; a retry works once the lock is gone."""

from __future__ import annotations

import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.plugin_helpers import PluginRepo
from tests.ui.conftest import pump
from tests.ui.test_plugins import (  # noqa: F401  (fixtures + helpers)
    host,
    install,
    repo,
    status,
)
from untitled3000.core import fileops
from untitled3000.services import plugin_manager


@pytest.fixture(autouse=True)
def _no_recycle_bin(monkeypatch: pytest.MonkeyPatch) -> None:
    """Deleting in place: never the real Recycle Bin."""
    monkeypatch.setattr(fileops, "has_recycle_bin", lambda _p: False)


def _failed(frame: Any) -> bool:
    return "Uninstall of sample_tools failed" in status(frame)


def test_partial_delete_shows_the_plugin_as_broken(
    host: Any,  # noqa: F811  (the fixtures imported above)
    u3k: Any,
    repo: PluginRepo,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install(host, repo.url)
    rec = host.records["sample_tools"]
    path = rec.path
    assert rec.state == "inactive" and "sample_tools.insert_greeting" in u3k.app.registry
    deleting, gate = threading.Event(), threading.Event()

    def half_rmtree(p: Path) -> None:
        deleting.set()
        assert gate.wait(10)
        (p / "plugin.json").unlink()  # the manifest goes, the rest stays
        raise PermissionError(13, "Access denied", str(p / "main.py"))

    monkeypatch.setattr(plugin_manager, "force_rmtree", half_rmtree)
    mgr = host.manager
    try:
        assert mgr.uninstall("sample_tools")
        assert pump(deleting.is_set, timeout=10)
        # while the folder is being deleted nothing of the plugin can start
        assert rec.state == "disabled" and "being uninstalled" in rec.error
        assert "sample_tools.insert_greeting" not in u3k.app.registry
        assert host.activate("sample_tools") is False
        assert rec.state == "disabled" and rec.runtime is None
    finally:
        gate.set()
    assert pump(lambda: not mgr.busy, timeout=10)
    assert pump(lambda: _failed(u3k))
    # not half removed: still installed, but shown as broken and unable to start
    assert host.records.get("sample_tools") is rec
    assert host.store.get("sample_tools") is not None
    assert path.is_dir() and not (path / "plugin.json").exists()
    assert rec.state == "invalid" and rec.error and "being uninstalled" not in rec.error
    assert rec.manifest is None
    assert host.activate("sample_tools") is False
    assert "sample_tools.insert_greeting" not in u3k.app.registry


@pytest.fixture
def locked_file(request: pytest.FixtureRequest) -> Iterator[Any]:
    """Open handles that are closed in teardown (Windows refuses to delete an open file)."""
    handles: list[Any] = []
    yield handles
    for h in handles:
        h.close()


@pytest.mark.skipif(sys.platform != "win32", reason="an open file blocks deleting only on Windows")
def test_open_file_blocks_the_delete_then_a_retry_succeeds(
    host: Any,  # noqa: F811
    u3k: Any,
    repo: PluginRepo,  # noqa: F811
    locked_file: list[Any],
) -> None:
    install(host, repo.url)
    rec = host.records["sample_tools"]
    path = rec.path
    locked = path / "plugin.json"
    locked_file.append(open(locked, "rb"))  # noqa: SIM115  (closed by the fixture)
    mgr = host.manager
    assert mgr.uninstall("sample_tools")
    assert pump(lambda: not mgr.busy and _failed(u3k), timeout=30)
    assert host.records.get("sample_tools") is rec and host.store.get("sample_tools") is not None
    assert locked.exists()  # what could not be deleted is still there
    assert rec.state != "disabled" and "being uninstalled" not in rec.error
    # the lock goes away: uninstalling again finishes the job
    locked_file.pop().close()
    assert mgr.uninstall("sample_tools")
    assert pump(lambda: "sample_tools" not in host.records, timeout=30)
    assert not path.exists()
    assert host.store.get("sample_tools") is None
