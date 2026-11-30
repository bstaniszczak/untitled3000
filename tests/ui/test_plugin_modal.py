"""A modal-editor plugin in the real editor, through its manifest and the Plugin API 1.1.0
additions only: the fixture plugin ``modal`` (tests/plugin_fixtures/modal) installed from a
local bare git repository. Its key bindings are gated by its own per-view context key
``modal.mode``; it shows the mode in a status bar field, a block caret in normal mode,
overtype in replace mode, makes each insert session one undo step and swallows typed
characters no binding took in normal mode. Keys go through the window's real key routing
(``MainFrame._on_char_hook``, EVT_CHAR on the editor).

The API calls one by one: ``test_plugin_api_ui.py``."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import wx
import wx.stc as stc

from tests.plugin_helpers import GIT, PluginRepo, isolated_git_env
from tests.ui.conftest import pump
from tests.ui.test_plugin_api_ui import type_char

MODULE = "u3k_plugins.modal.main"
FIELD = "plugin:modal.mode"


@pytest.fixture
def modal(u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The installed + active ``modal`` plugin's module (``TYPED``)."""
    if GIT is None:
        pytest.skip("git not found")
    for k, v in isolated_git_env(tmp_path / "gitcfg").items():
        monkeypatch.setenv(k, v)
    host = u3k.app.plugins
    host.start(defer=False)
    repo = PluginRepo(tmp_path / "remote", "modal")
    repo.publish("1.0.0")
    mgr = host.manager
    assert mgr.install(repo.url)
    assert pump(lambda: not mgr.busy, timeout=30)
    assert host.records["modal"].state == "active"  # on_startup
    yield sys.modules[MODULE]
    host.shutdown()
    for mod in [m for m in sys.modules if m.startswith("u3k_plugins")]:
        del sys.modules[mod]


def press(frame: Any, code: int, *, shift: bool = False) -> None:
    """A key press through the window's key routing (bindings run after the event)."""
    evt = wx.KeyEvent(wx.wxEVT_CHAR_HOOK)
    evt.SetKeyCode(code)
    evt.SetShiftDown(shift)
    frame._on_char_hook(evt)
    pump(lambda: False, timeout=0.05)  # the bound command runs via CallAfter


def mode(frame: Any) -> Any:
    return frame.context_keys().get("modal.mode")


def field_text(frame: Any) -> str:
    return frame.status.GetStatusText(frame.ext.status.index(FIELD))


def caret_style(ed: Any) -> int:
    return ed.GetCaretStyle() & 0xF


def test_modal_plugin_modes_keys_caret_status_and_undo(u3k: Any, modal: Any) -> None:
    ed = u3k.new_file()  # file_opened: the plugin puts the view in normal mode
    assert mode(u3k) == "normal" and u3k.context_keys()["modal.on"] is True
    assert field_text(u3k) == "NORMAL"
    assert caret_style(ed) == stc.STC_CARETSTYLE_BLOCK
    ed.SetText("abc")
    ed.EmptyUndoBuffer()
    ed.GotoPos(0)
    # normal mode: "x" is bound (its when clause holds) and deletes; typed text is swallowed
    press(u3k, ord("X"))
    assert ed.GetText() == "bc"
    type_char(ed, "ą")
    assert ed.GetText() == "bc" and modal.TYPED == ["ą"]
    # "i": insert mode — the bindings' when clauses are false now, typing goes in
    press(u3k, ord("I"))
    assert mode(u3k) == "insert" and field_text(u3k) == "-- INSERT --"
    assert caret_style(ed) == stc.STC_CARETSTYLE_LINE
    press(u3k, ord("X"))  # not bound in insert mode: nothing runs
    assert ed.GetText() == "bc"
    type_char(ed, "x")
    type_char(ed, "ą")
    ed.InsertText(ed.GetLength(), "!")  # not next to the typing: a separate edit
    assert ed.GetText() == "xąbc!" and modal.TYPED == ["ą"]
    press(u3k, wx.WXK_ESCAPE)
    assert mode(u3k) == "normal" and field_text(u3k) == "NORMAL"
    assert caret_style(ed) == stc.STC_CARETSTYLE_BLOCK
    # the insert session is one undo step
    ed.Undo()
    assert ed.GetText() == "bc"
    ed.Undo()
    assert ed.GetText() == "abc"
    # "R": replace mode = overtype
    press(u3k, ord("R"), shift=True)
    assert mode(u3k) == "replace" and field_text(u3k) == "-- REPLACE --" and ed.GetOvertype()
    press(u3k, wx.WXK_ESCAPE)
    assert mode(u3k) == "normal" and not ed.GetOvertype()


def test_modal_plugin_modes_are_per_view(u3k: Any, modal: Any) -> None:
    a = u3k.new_file()
    press(u3k, ord("I"))
    assert mode(u3k) == "insert"
    b = u3k.new_file()  # another tab: its own mode
    keys = u3k.app.plugins.ui.context_keys  # (frame, focused editor) -> the plugin keys
    assert keys(u3k, b)["modal.mode"] == "normal"
    assert keys(u3k, a)["modal.mode"] == "insert"
    assert caret_style(a) == stc.STC_CARETSTYLE_LINE
    assert caret_style(b) == stc.STC_CARETSTYLE_BLOCK


def test_disabling_the_modal_plugin_restores_the_editor(u3k: Any, modal: Any) -> None:
    ed = u3k.new_file()
    ed.SetText("abc")
    ed.EmptyUndoBuffer()
    press(u3k, ord("R"), shift=True)  # replace mode: overtype, an open undo group
    ed.InsertText(0, "p")
    host = u3k.app.plugins
    host.disable("modal")
    assert caret_style(ed) == stc.STC_CARETSTYLE_LINE and not ed.GetOvertype()
    with pytest.raises(KeyError):
        u3k.ext.status.index(FIELD)
    assert "modal.mode" not in u3k.context_keys() and "modal.on" not in u3k.context_keys()
    assert not host.ui.text_hooks
    type_char(ed, "z")  # typing goes in again (the hook is gone)
    assert "z" in ed.GetText()
    ed.InsertText(ed.GetLength(), "!")  # the group was ended: separate steps again
    ed.Undo()  # an open group would take back "p" and "z" too
    text = ed.GetText()
    assert "p" in text and "z" in text and not text.endswith("!")
    press(u3k, ord("I"))  # the bindings are gone with the plugin
    assert "modal.mode" not in u3k.context_keys()
