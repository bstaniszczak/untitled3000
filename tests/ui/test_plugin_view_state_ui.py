"""``View.set_state`` (Plugin API 1.2.0) in the real editor: a plugin's per-tab state goes
into the session and comes back with the tab — a file tab (restored lazily: the state is on
the buffer before ``file_opened``) and an empty untitled tab (kept only for its state,
restored clean). Without windows: ``test_plugin_view_state.py``."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.ui.conftest import pump, wait_tabs
from untitled3000.core.paths import normalize_path
from untitled3000.ui.lazy_tabs import TabPlaceholder
from untitled3000.ui.plugins.host import PluginRecord
from untitled3000.ui.plugins.wx_api import PluginRuntime, WxView, WxWindow
from untitled3000.ui.workspace import capture

pytestmark = pytest.mark.gui


def _runtime(frame: Any, name: str = "sql_client") -> PluginRuntime:
    record = SimpleNamespace(name=name, manifest=SimpleNamespace(version="1.0.0"))
    return PluginRuntime(frame.app.plugins, record)  # type: ignore[arg-type]


def _running_plugin(frame: Any, path: Path, name: str = "sql_client") -> PluginRuntime:
    """A runtime of plugin ``name`` as in the running editor: the host started (it hears
    the editor's events, e.g. ``BufferOpened`` → ``file_opened``) and the plugin installed
    and active (a restored session keeps only installed plugins' state)."""
    host = frame.app.plugins
    host.start(defer=False)
    rec = PluginRecord(name, path, builtin=False, state="active")
    rt = PluginRuntime(host, rec)
    rec.runtime = rt
    host.records[name] = rec
    return rt


def test_state_survives_a_session_save_and_restore(u3k: Any, tmp_path: Path) -> None:
    frame = u3k  # the no-project window: its session is the scratch one
    f = normalize_path(tmp_path / "q.sql")
    f.write_bytes(b"select 1;\n")
    rt = _running_plugin(frame, tmp_path)
    w = WxWindow(frame, rt)
    console = w.new_file(state={"connection": "dev"}, title="SQL console")
    assert console.get_state() == {"connection": "dev"}
    assert not console.is_dirty
    got: list[Any] = []
    w.open_file(f, then=got.append)
    assert pump(lambda: bool(got))
    got[0].set_state({"connection": "prod", "limit": 50})
    frame.notebook.SetSelection(0)

    session, buffers, _h = capture(frame)
    tabs = session.groups[0].tabs
    by_name = {t.display_name: t for t in tabs}
    assert by_name["SQL console"].plugin_state == {"sql_client": {"connection": "dev"}}
    assert not by_name["SQL console"].dirty
    assert buffers[by_name["SQL console"].buffer_id or ""][0] == ""
    assert by_name["q.sql"].plugin_state == {"sql_client": {"connection": "prod", "limit": 50}}

    assert frame.workspace.save_sync()
    frame.close_all_silently()
    assert frame.notebook.GetPageCount() == 0
    frame.workspace.load(None)
    wait_tabs(frame)
    assert frame.notebook.GetPageCount() == 2

    seen: dict[str, Any] = {}

    def opened(event: Any) -> None:
        seen[event.view.path.name if event.view.path else "untitled"] = event.view.get_state()

    rt.events.on("file_opened", opened)
    for i in range(2):
        frame.notebook.SetSelection(i)
        assert pump(lambda: not isinstance(frame.notebook.GetCurrentPage(), TabPlaceholder))
    views = {v.buffer.display_name: WxView(v, rt) for v in frame.views()}
    assert views["SQL console"].get_state() == {"connection": "dev"}
    assert not views["SQL console"].is_dirty  # restored clean: closing it asks nothing
    assert views["q.sql"].get_state() == {"connection": "prod", "limit": 50}
    assert seen.get("q.sql") == {"connection": "prod", "limit": 50}  # before file_opened


def test_another_plugin_sees_nothing_and_uninstall_forgets(u3k: Any) -> None:
    frame = u3k
    a, b = _runtime(frame, "sql_client"), _runtime(frame, "other")
    view = WxWindow(frame, a).new_file(state={"x": 1})
    ed = frame.active_view()
    assert WxView(ed, b).get_state() == {}
    WxView(ed, b).set_state({"y": 2})
    frame.app.plugins.forget_view_state("sql_client")
    assert view.get_state() == {}
    assert WxView(ed, b).get_state() == {"y": 2}
