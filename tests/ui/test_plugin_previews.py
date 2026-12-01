"""Preview providers and tab toolbars (API 1.2.0) in the real editor: the Markdown preview as
the built-in provider (generic commands, aliases, memory in the session), and the fixture
plugin ``previewdemo`` (tests/plugin_fixtures/previewdemo) — a ``side`` + ``toggle``
provider for ``*.demo``, a ``bottom`` + ``always`` provider for ``*.demob`` and a tab
toolbar — with real web views (skipped without one; CI requires them).

Without windows: ``test_plugin_previews_model.py``; the Markdown page itself:
``test_preview.py``."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import wx

from tests.plugin_helpers import GIT, PluginRepo, isolated_git_env
from tests.ui.conftest import pump, wait_project, wait_tabs
from untitled3000.core.paths import normalize_path
from untitled3000.core.session import GroupState, Session, SidebarState, ViewState
from untitled3000.ui.workspace import capture

pytestmark = pytest.mark.needs_webview

MODULE = "u3k_plugins.previewdemo.main"


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path.resolve()) is not None)
    view = frame.find_view(path.resolve())
    assert pump(lambda: view.page.previews.provider is None or view.page.md_bar is not None)
    return view


def _tab_state(frame: Any, path: Path) -> ViewState:
    session, _b, _h = capture(frame)
    return next(t for g in session.groups for t in g.tabs if t.path == path.resolve())


def _saved(frame: Any, path: Path) -> dict[str, Any]:
    """The tab's ``preview`` session field (it must be there)."""
    preview = _tab_state(frame, path).preview
    assert preview is not None
    return preview


# -- Markdown: the built-in provider ------------------------------------------------------------
def test_markdown_generic_commands_and_aliases(u3k: Any, tmp_path: Path) -> None:
    p = tmp_path / "doc.md"
    p.write_text("# Title\n\ntext\n", encoding="utf-8")
    view = _open(u3k, p)
    page = view.page
    assert page.previews.provider is not None and page.previews.provider.key == "markdown"
    assert page.preview is None  # nothing built before the first show
    assert u3k.run_command("view.toggle_preview")
    assert page.md_shown == "preview" and page.preview is not None and page.preview.IsShown()
    assert u3k.run_command("markdown.toggle_preview")  # the alias: back to Edit
    assert page.md_shown == "edit" and view.IsShown() and not page.preview.IsShown()
    assert u3k.run_command("view.toggle_preview_layout")
    assert page.splitter.IsSplit() and page.current_layout() == "split"
    assert page.splitter.GetSplitMode() == wx.SPLIT_VERTICAL  # Markdown: side by side
    assert u3k.run_command("markdown.toggle_side_by_side")  # the alias
    assert not page.splitter.IsSplit() and page.current_layout() == "tabs"
    # toggle mode: the panel command is Toggle Preview
    assert u3k.run_command("view.toggle_preview_panel")
    assert page.md_shown == "preview"


def test_generic_commands_in_a_tab_without_a_preview(u3k: Any, tmp_path: Path) -> None:
    p = tmp_path / "a.py"
    p.write_text("x = 1\n")
    view = _open(u3k, p)
    for cmd in ("view.toggle_preview", "view.toggle_preview_layout", "view.toggle_preview_panel"):
        u3k.run_command(cmd)
    assert view.page.md_bar is None and view.page.previews.content is None
    assert view.IsShown()


def test_markdown_tab_remembers_its_preview_across_a_session(u3k: Any, tmp_path: Path) -> None:
    p = tmp_path / "notes.md"
    p.write_text("# Notes\n\n" + "line\n" * 50, encoding="utf-8")
    view = _open(u3k, p)
    page = view.page
    assert _tab_state(u3k, p).preview is None  # nothing chosen: nothing saved
    page.toggle_markdown_layout()  # side by side
    sp = page.splitter
    assert sp.IsSplit()
    width = sp.GetClientSize().width
    sp.SetSashPosition(width // 4)
    evt = wx.SplitterEvent(wx.wxEVT_SPLITTER_SASH_POS_CHANGED, sp)
    evt.SetSashPosition(width // 4)
    sp.ProcessWindowEvent(evt)  # what a drag of the sash sends
    saved = _tab_state(u3k, p).preview
    assert saved is not None
    assert saved["provider"] == "markdown" and saved["layout"] == "split"
    assert saved["sash"] == pytest.approx(0.25, abs=0.02)

    # the same tab in a restored session: side by side again, the sash where it was
    root = normalize_path(tmp_path / "restored")
    root.mkdir()
    q = root / "notes.md"
    q.write_text(p.read_text(encoding="utf-8"), encoding="utf-8")
    state = ViewState(path=q, display_name=q.name, syntax="markdown", preview=saved)
    session = Session(project_root=root, groups=[GroupState([state], 0)], sidebar=SidebarState())
    u3k.app.sessions.save(session, {}, {})
    u3k.workspace.load(root)
    wait_project(u3k)
    wait_tabs(u3k)
    restored = u3k.find_view(q)
    assert restored is not None
    rpage = restored.page
    assert pump(lambda: rpage.splitter.IsSplit(), timeout=10)
    assert rpage.current_layout() == "split"
    rw = rpage.splitter.GetClientSize().width
    assert rpage.splitter.GetSashPosition() == pytest.approx(rw * 0.25, abs=rw * 0.05)
    assert _tab_state(u3k, q).preview == saved


def test_untitled_markdown_tab_keeps_its_preview_state(u3k: Any) -> None:
    view = u3k.new_file()
    view.set_syntax("markdown")
    view.AddText("# Draft\n")
    assert pump(lambda: view.page.md_bar is not None)
    view.page.show_markdown("preview")
    session, _b, _h = capture(u3k)
    tab = next(t for g in session.groups for t in g.tabs if t.path is None)
    assert tab.preview is not None and tab.preview["shown"] == "preview"


# -- a plugin's providers -----------------------------------------------------------------------
@pytest.fixture
def previewdemo(u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The installed + active ``previewdemo`` plugin's module."""
    if GIT is None:
        pytest.skip("git not found")
    for k, v in isolated_git_env(tmp_path / "gitcfg").items():
        monkeypatch.setenv(k, v)
    host = u3k.app.plugins
    host.start(defer=False)
    repo = PluginRepo(tmp_path / "remote", "previewdemo")
    repo.publish("1.0.0")
    mgr = host.manager
    assert mgr.install(repo.url)
    assert pump(lambda: not mgr.busy, timeout=30)
    assert host.records["previewdemo"].state == "active"
    module = sys.modules[MODULE]
    for box in (module.CALLS, module.MESSAGES, module.RUNS, module.CHOSEN):
        box.clear()
    yield module
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def _calls(module: Any, name: str) -> list[Any]:
    return [d for n, d in module.CALLS if n == name]


def test_toggle_provider_is_lazy_and_hears_the_editor(
    u3k: Any, previewdemo: Any, tmp_path: Path
) -> None:
    p = tmp_path / "a.demo"
    p.write_text("hello\n", encoding="utf-8")
    view = _open(u3k, p)
    page = view.page
    assert page.previews.provider.key == "previewdemo.outline"
    assert page.previews.content is None and not _calls(previewdemo, "outline.factory")
    assert u3k.run_command("view.toggle_preview")
    assert _calls(previewdemo, "outline.factory") == [view.buffer.id]
    assert _calls(previewdemo, "outline.shown") == [None]
    content: Any = page.previews.content
    web = content.web
    assert pump(lambda: any(m.get("kind") == "loaded" for m in previewdemo.MESSAGES), 20)
    assert web.IsShown() and not view.IsShown()
    # side by side: both; the plugin hears edits (debounced), the caret, saves
    assert u3k.run_command("view.toggle_preview_layout")
    assert page.splitter.IsSplit() and page.splitter.GetSplitMode() == wx.SPLIT_VERTICAL
    view.GotoPos(view.GetLength())
    view.AddText("more text\n")
    assert pump(lambda: bool(_calls(previewdemo, "outline.text_changed")), timeout=5)
    assert pump(lambda: bool(_calls(previewdemo, "outline.caret_moved")), timeout=5)
    assert u3k.save_view(view)
    assert pump(lambda: bool(_calls(previewdemo, "outline.saved")), timeout=5)
    # the page's state goes with the tab
    assert pump(lambda: (page.previews.state.state or {}).get("chars", 0) > 6, timeout=10)
    assert _saved(u3k, p)["provider"] == "previewdemo.outline"
    # back to the editor alone: hidden, not disposed
    assert u3k.run_command("view.toggle_preview")
    assert _calls(previewdemo, "outline.hidden") == [None]
    assert not _calls(previewdemo, "outline.dispose")
    u3k.close_view(view)
    assert pump(lambda: _calls(previewdemo, "outline.dispose") == [None], timeout=5)


def test_always_provider_splits_below_and_collapses(
    u3k: Any, previewdemo: Any, tmp_path: Path
) -> None:
    p = tmp_path / "b.demob"
    p.write_text("panel\n", encoding="utf-8")
    view = _open(u3k, p)
    page = view.page
    sp = page.splitter
    assert pump(lambda: sp.IsSplit(), timeout=10)  # always: split from the first show
    assert sp.GetSplitMode() == wx.SPLIT_HORIZONTAL  # bottom
    assert _calls(previewdemo, "panel.factory") == [view.buffer.id]
    assert u3k.run_command("view.toggle_preview_layout")  # not for "always": no change
    assert sp.IsSplit()
    assert u3k.run_command("view.toggle_preview_panel")
    assert not sp.IsSplit() and view.IsShown()
    assert page.previews.state.collapsed
    assert _calls(previewdemo, "panel.hidden") == [None]
    assert u3k.run_command("view.toggle_preview")  # in an always tab: the same
    assert sp.IsSplit()
    assert _saved(u3k, p)["collapsed"] is False


def test_plugin_reads_and_changes_the_layout_and_hears_the_user(
    u3k: Any, previewdemo: Any, tmp_path: Path
) -> None:
    from untitled3000 import api

    p = tmp_path / "s.demob"
    p.write_text("select 1\n", encoding="utf-8")
    view = _open(u3k, p)
    page = view.page
    sp = page.splitter
    assert pump(lambda: sp.IsSplit(), timeout=10)
    panel = previewdemo.PROVIDERS["panel"]
    rt = u3k.app.plugins.records["previewdemo"].runtime
    pv = rt.view(view)
    state = panel.state(pv)
    assert state == api.PreviewLayoutState(
        "previewdemo.panel", "always", "split", "edit", False, True, True
    )
    assert previewdemo.PROVIDERS["outline"].state(pv) is None  # not its tab
    # the user collapses it: the session hears the new layout
    assert u3k.run_command("view.toggle_preview_panel")
    changed = _calls(previewdemo, "panel.layout_changed")
    assert [s.collapsed for s in changed] == [True]
    assert panel.state(pv).collapsed and not panel.state(pv).preview_visible
    # the plugin expands it (e.g. a query ran): no focus taken, the session hears it too
    assert panel.show(pv)
    assert sp.IsSplit() and not page.previews.state.collapsed
    assert [s.collapsed for s in _calls(previewdemo, "panel.layout_changed")] == [True, False]
    assert panel.hide(pv) and not sp.IsSplit()
    assert _saved(u3k, p)["collapsed"] is True

    # a toggle provider: show with a layout, hide back to the editor
    q = tmp_path / "s.demo"
    q.write_text("x\n", encoding="utf-8")
    other = _open(u3k, q)
    outline = previewdemo.PROVIDERS["outline"]
    ov = rt.view(other)
    assert outline.state(ov).layout == "tabs" and not outline.state(ov).preview_visible
    assert outline.show(ov, layout="split")
    assert other.page.splitter.IsSplit() and outline.state(ov).editor_visible
    assert outline.hide(ov)
    s = outline.state(ov)
    assert (s.layout, s.shown, s.preview_visible) == ("tabs", "edit", False)
    # the first show made the session: it hears that change too (after the factory)
    changes = _calls(previewdemo, "outline.layout_changed")
    assert [x.layout for x in changes] == ["split", "tabs"]


def test_content_condition_brings_the_preview_with_the_text(
    u3k: Any, previewdemo: Any, tmp_path: Path
) -> None:
    p = tmp_path / "part.py"
    p.write_text("x = 1\n", encoding="utf-8")
    view = _open(u3k, p)
    page = view.page
    pump(lambda: False, timeout=0.3)
    previews: Any = page.previews  # (not narrowed: it changes below)
    assert previews.provider is None and page.md_bar is None

    def bar_shown() -> bool:
        bar: Any = page.md_bar
        return bar is not None and bar.IsShown()

    messages: list[str] = []
    real = u3k.set_status_message
    u3k.set_status_message = lambda m, *a, **k: (messages.append(m), real(m, *a, **k))
    try:
        u3k.run_command("view.toggle_preview")  # no provider applies: today's message
    finally:
        u3k.set_status_message = real
    assert "No preview for this tab" in messages
    # an edit that qualifies: the provider comes once typing pauses
    view.GotoPos(0)
    view.AddText("import democad\n")
    assert pump(lambda: previews.provider is not None, timeout=5)
    provider: Any = previews.provider
    assert provider.key == "previewdemo.cad"
    assert pump(lambda: bar_shown(), timeout=5)
    assert u3k.run_command("view.toggle_preview")
    assert _calls(previewdemo, "cad.factory") == [view.buffer.id]
    assert u3k.run_command("view.toggle_preview_layout")  # typing next to it
    # the plugin's own condition (applies) says no: the preview goes
    view.GotoPos(0)
    view.AddText("# nocad\n")
    assert pump(lambda: previews.provider is None, timeout=5)
    assert _calls(previewdemo, "cad.dispose") == [None]
    assert view.IsShown() and not bar_shown()
    # saved without the import: still none after the save
    view.SetText("print(1)\n")
    assert u3k.save_view(view)
    pump(lambda: False, timeout=0.7)
    assert previews.provider is None


def test_preview_only_tab_never_loads_the_text(u3k: Any, previewdemo: Any, tmp_path: Path) -> None:
    from untitled3000 import api

    p = tmp_path / "run.wave"
    p.write_text("signal 1\n", encoding="utf-8")
    view = _open(u3k, p)
    page = view.page
    assert view.buffer.preview_only == "previewdemo.wave"
    assert view.GetLength() == 0 and view.GetReadOnly()  # never read into the editor
    assert pump(lambda: page.previews.content is not None, timeout=10)
    assert _calls(previewdemo, "wave.read") == ["signal 1\n"]  # the plugin reads it
    web = page.previews.content.web
    assert web.IsShown() and not view.IsShown() and not page.md_bar.IsShown()
    rt = u3k.app.plugins.records["previewdemo"].runtime
    state = previewdemo.PROVIDERS["wave"].state(rt.view(view))
    assert state.preview_only and state.preview_visible and not state.editor_visible
    assert not previewdemo.PROVIDERS["wave"].hide(rt.view(view))  # no editor to go back to
    # the layout commands do nothing; saving writes nothing; never dirty
    for cmd in ("view.toggle_preview", "view.toggle_preview_layout", "view.toggle_preview_panel"):
        assert u3k.run_command(cmd)
    assert web.IsShown() and not view.IsShown()
    assert u3k.save_view(view) and p.read_text(encoding="utf-8") == "signal 1\n"
    assert not view.dirty
    # the file changes on disk: the session hears it, the editor stays empty
    p.write_text("signal 2\n", encoding="utf-8")
    u3k.reload_view(view)
    assert _calls(previewdemo, "wave.file_changed") == ["signal 2\n"]
    from untitled3000.core.watch import Changed

    p.write_text("signal 3\n", encoding="utf-8")
    st = p.stat()
    u3k.handle_disk_event(Changed(p, st.st_mtime_ns, st.st_size))  # what the watcher sends
    u3k.handle_disk_event(Changed(p, st.st_mtime_ns, st.st_size))  # the same state: once
    assert _calls(previewdemo, "wave.file_changed") == ["signal 2\n", "signal 3\n"]
    assert view.GetLength() == 0
    # the session keeps it as a preview-only tab
    assert _tab_state(u3k, p).preview_only == "previewdemo.wave"
    # opening it again: the same tab
    u3k.open_file(p)
    pump(lambda: False, timeout=0.2)
    assert [v for v in u3k.views() if v.buffer.path == p.resolve()] == [view]
    # Reopen as Text: the editor, in the same place
    idx = u3k.page_index(view)
    assert u3k.run_command("file.reopen_as_text")
    assert pump(lambda: not view, timeout=5)
    text_view = u3k.find_view(p.resolve())
    assert text_view is not None and text_view.buffer.preview_only is None
    assert text_view.GetText().splitlines() == ["signal 3"]
    assert u3k.page_index(text_view) == idx
    assert _tab_state(u3k, p).preview_only is None
    assert isinstance(state, api.PreviewLayoutState)


def test_preview_only_tab_restored_before_its_plugin_waits_for_it(
    u3k: Any, previewdemo: Any, tmp_path: Path
) -> None:
    host = u3k.app.plugins
    host.deactivate("previewdemo")
    root = normalize_path(tmp_path / "proj")
    root.mkdir()
    p = root / "big.wave"
    p.write_bytes(b"\x00\x01binary\xff" * 1000)  # binary: never opened as text
    state = ViewState(path=p, display_name=p.name, preview_only="previewdemo.wave")
    session = Session(project_root=root, groups=[GroupState([state], 0)], sidebar=SidebarState())
    u3k.app.sessions.save(session, {}, {})
    u3k.workspace.load(root)
    wait_project(u3k)
    wait_tabs(u3k)
    assert pump(lambda: u3k.find_view(p) is not None, timeout=10)
    view = u3k.find_view(p)
    page = view.page
    assert view.GetLength() == 0 and page.previews.provider is None
    missing = page.previews._missing
    assert missing is not None and missing.IsShown() and not view.IsShown()
    assert "previewdemo" in missing.text.GetLabel()
    assert _tab_state(u3k, p).preview_only == "previewdemo.wave"  # kept as it was
    assert host.activate("previewdemo")
    assert pump(lambda: page.previews.content is not None, timeout=10)
    assert not missing.IsShown() and page.previews.content.web.IsShown()


def test_preview_surface_visibility_follows_its_tab(
    u3k: Any, previewdemo: Any, tmp_path: Path
) -> None:
    p = tmp_path / "v.demob"
    p.write_text("v\n", encoding="utf-8")
    view = _open(u3k, p)
    assert pump(lambda: view.page.splitter.IsSplit(), timeout=10)
    surface = previewdemo.SURFACES[f"panel:{view.buffer.id}"]
    assert surface.visible
    heard: list[bool] = []
    surface.on_visible(heard.append)
    other = tmp_path / "other.txt"
    other.write_text("x\n", encoding="utf-8")
    _open(u3k, other)  # another tab in front: the preview is not on screen
    assert pump(lambda: heard == [False], timeout=5) and not surface.visible
    u3k.focus_view(view)
    assert pump(lambda: heard == [False, True], timeout=5) and surface.visible
    assert u3k.run_command("view.toggle_preview_panel")  # collapsed
    assert pump(lambda: heard == [False, True, False], timeout=5)


def test_always_provider_waits_for_a_background_tab(
    u3k: Any, previewdemo: Any, tmp_path: Path
) -> None:
    front = tmp_path / "front.txt"
    front.write_text("x\n")
    back = tmp_path / "back.demob"
    back.write_text("y\n")
    shown = _open(u3k, front)
    # focus=False too: focusing the new editor would make the notebook select its tab
    u3k.open_file(back, focus=False, select=False)
    assert pump(lambda: u3k.find_view(back.resolve()) is not None)
    page = u3k.find_view(back.resolve()).page
    pump(lambda: False, timeout=0.5)
    assert u3k.active_view() is shown  # still in the background
    assert page.previews.content is None  # never built for a tab nobody sees
    u3k.focus_view(page.view)
    assert pump(lambda: page.splitter.IsSplit(), timeout=10)


def test_plugin_stop_takes_the_preview_out_and_keeps_the_state(
    u3k: Any, previewdemo: Any, tmp_path: Path
) -> None:
    p = tmp_path / "c.demo"
    p.write_text("c\n")
    view = _open(u3k, p)
    page = view.page
    u3k.run_command("view.toggle_preview_layout")
    assert page.splitter.IsSplit()
    u3k.app.plugins.shutdown()
    assert _calls(previewdemo, "outline.dispose") == [None]
    assert not page.splitter.IsSplit() and view.IsShown()
    assert page.previews.provider is None and not page.md_bar.IsShown()
    assert _saved(u3k, p)["layout"] == "split"  # for when it comes back


def test_choose_preview_switches_between_providers(
    u3k: Any, previewdemo: Any, tmp_path: Path
) -> None:
    p = tmp_path / "d.demo"
    p.write_text("d\n")
    view = _open(u3k, p)
    page = view.page
    reg = u3k.app.previews
    found = reg.matching(syntax=view.buffer.syntax, path=view.buffer.path, root=None)
    assert [x.key for x in found] == ["previewdemo.outline"]
    assert not page.previews.choose("markdown")  # does not apply to *.demo
    assert page.previews.provider.key == "previewdemo.outline"
    assert u3k.run_command("view.choose_preview", {"provider": "previewdemo.outline"})
    assert page.previews.visible


# -- the tab toolbar ----------------------------------------------------------------------------
def _toolbar(page: Any) -> Any:
    assert pump(lambda: "previewdemo.bar" in page.toolbars.panels, timeout=5)
    return page.toolbars.panels["previewdemo.bar"]


def test_tab_toolbar_controls_values_and_keys(u3k: Any, previewdemo: Any, tmp_path: Path) -> None:
    p = tmp_path / "t.demo"
    p.write_text("t\n")
    view = _open(u3k, p)
    panel = _toolbar(view.page)
    assert panel.GetPosition().y < view.page.splitter.GetPosition().y  # above the editor
    label = panel.controls["status"][1]
    choice = panel.controls["conn"][1]
    run = panel.controls["run"][1]
    flag = panel.controls["flag"][1]
    assert label.GetLabel() == "idle"
    assert list(choice.GetItems()) == ["local", "staging", f"view-{view.buffer.id}"]
    assert not run.IsEnabled()  # when: previewdemo.ready
    rt = u3k.app.plugins.records["previewdemo"].runtime
    rt.set_context("previewdemo.ready", True)
    assert pump(lambda: run.IsEnabled(), timeout=5)
    run.ProcessWindowEvent(wx.CommandEvent(wx.wxEVT_BUTTON, run.GetId()))
    runs = previewdemo.RUNS
    assert runs == [view.buffer.id]
    assert label.GetLabel() == "ran 1"  # set_value from the command
    choice.SetSelection(1)
    choice.ProcessWindowEvent(wx.CommandEvent(wx.wxEVT_CHOICE, choice.GetId()))
    chosen = previewdemo.CHOSEN
    assert chosen == [(view.buffer.id, "staging")]
    assert not flag.GetValue()
    flag.ProcessWindowEvent(wx.CommandEvent(wx.wxEVT_TOGGLEBUTTON, flag.GetId()))
    assert flag.GetValue() and previewdemo.FLAGS[view.buffer.id]
    # Escape in the bar: back to the editor
    focused: list[bool] = []
    view.SetFocus = lambda: focused.append(True)  # quiet test windows get no real focus
    key = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    key.SetKeyCode(wx.WXK_ESCAPE)
    panel._on_key(key)
    assert focused == [True]


def test_tab_toolbar_only_in_matching_tabs(u3k: Any, previewdemo: Any, tmp_path: Path) -> None:
    p = tmp_path / "plain.txt"
    p.write_text("x\n")
    view = _open(u3k, p)
    pump(lambda: False, timeout=0.3)
    assert view.page.toolbars.panels == {}
    q = tmp_path / "x.demob"
    q.write_text("x\n")
    other = _open(u3k, q)
    _toolbar(other.page)
    u3k.app.plugins.shutdown()
    assert other.page.toolbars.panels == {}
