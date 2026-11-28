"""Manual end-to-end check: real keyboard input reaches the editor (incl. AltGr letters).

Not collected by pytest (needs a foreground window and OS-level synthetic input).
Regression for an early bug: menu labels registered bare-key accelerators, so typing "x" ran Cut
and "a" ran Select All; AltGr letters (ą, ś) did not type.

Run: uv run python tests/manual/keys_typing.py   → prints OK or the typed text.
An empty result usually means Windows refused to give the window foreground focus — rerun
and don't touch mouse/keyboard while it runs.
"""

from __future__ import annotations

import ctypes
import os
import sys
import tempfile

os.environ["U3K_HOME"] = tempfile.mkdtemp()

import wx

from untitled3000.core.paths import default_paths
from untitled3000.ui.app import Application, configure_wx
from untitled3000.ui.commands import register_builtin_commands
from untitled3000.ui.main_frame import MainFrame

EXPECTED = "xabąś"
VK_RMENU, KEYUP, EXTENDED = 0xA5, 2, 1


def main() -> int:
    wx_app = wx.App(False)
    configure_wx()
    app = Application(default_paths())
    register_builtin_commands(app.registry)
    frame = MainFrame(app)
    frame.Show()
    view = frame.new_file()
    u32 = ctypes.windll.user32
    sim = wx.UIActionSimulator()
    result: list[str] = []

    def focus() -> None:
        fg_tid = u32.GetWindowThreadProcessId(u32.GetForegroundWindow(), None)
        me = ctypes.windll.kernel32.GetCurrentThreadId()
        u32.AttachThreadInput(me, fg_tid, True)
        u32.SetForegroundWindow(frame.GetHandle())
        u32.BringWindowToTop(frame.GetHandle())
        u32.AttachThreadInput(me, fg_tid, False)
        frame.Raise()
        view.SetFocus()

    def altgr(vk: int) -> None:
        u32.keybd_event(VK_RMENU, 0x38, EXTENDED, 0)
        u32.keybd_event(vk, 0, 0, 0)
        u32.keybd_event(vk, 0, KEYUP, 0)
        u32.keybd_event(VK_RMENU, 0x38, EXTENDED | KEYUP, 0)

    steps = [
        focus,
        lambda: sim.Char(ord("x")),
        lambda: sim.Char(ord("a")),
        lambda: sim.Char(ord("b")),
        lambda: altgr(ord("A")),
        lambda: altgr(ord("S")),
    ]

    def run(i: int = 0) -> None:
        if i < len(steps):
            steps[i]()
            # the first synthetic key right after taking focus tends to get lost
            wx.CallLater(700 if i == 0 else 250, run, i + 1)
            return
        result.append(view.GetText())
        view.SetSavePoint()
        frame.Close(force=True)

    wx.CallLater(300, run)
    wx_app.MainLoop()
    app.shutdown()
    text = result[0] if result else ""
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    print(
        "OK"
        if text == EXPECTED
        else f"FAIL: typed {text!r}, expected {EXPECTED!r} "
        "(needs a Polish keyboard layout for AltGr letters)"
    )
    return 0 if text == EXPECTED else 1


if __name__ == "__main__":
    sys.exit(main())
