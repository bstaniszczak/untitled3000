"""Spike 7: can a menu item *display* a shortcut without registering a wx accelerator?

Variants for a "Save" item, with a CHAR_HOOK that always Skip()s:
  A: "Save\tCtrl+S"            (normal → accelerator expected to fire)
  B: "Save\tCtrl⁠+S"      (word joiner breaks parsing → display only?)
Also prints the label wx reports back.
Run: uv run python spikes/s07_menu_label_accel.py
"""

from __future__ import annotations

import ctypes
import sys

import wx
import wx.stc as stc

VARIANT = sys.argv[1] if len(sys.argv) > 1 else "A"
LABEL = {"A": "Save\tCtrl+S", "B": "Save\tCtrl⁠+S"}[VARIANT]


class F(wx.Frame):
    def __init__(self) -> None:
        super().__init__(None, title=f"s07 {VARIANT}", size=(400, 300))
        mb = wx.MenuBar()
        m = wx.Menu()
        self.item = m.Append(wx.ID_ANY, LABEL)
        mb.Append(m, "&File")
        self.SetMenuBar(mb)
        self.ed = stc.StyledTextCtrl(self)
        self.fired = 0
        self.Bind(wx.EVT_MENU, self.on_menu, self.item)
        self.Bind(wx.EVT_CHAR_HOOK, lambda e: e.Skip())
        wx.CallLater(300, self.go)

    def on_menu(self, _e: wx.CommandEvent) -> None:
        self.fired += 1

    def focus(self) -> None:
        u32 = ctypes.windll.user32
        hwnd = self.GetHandle()
        fg = u32.GetForegroundWindow()
        fg_tid = u32.GetWindowThreadProcessId(fg, None)
        my_tid = ctypes.windll.kernel32.GetCurrentThreadId()
        u32.AttachThreadInput(my_tid, fg_tid, True)
        u32.SetForegroundWindow(hwnd)
        u32.BringWindowToTop(hwnd)
        u32.AttachThreadInput(my_tid, fg_tid, False)
        self.Raise()
        self.ed.SetFocus()

    def go(self) -> None:
        self.focus()
        wx.CallLater(200, self.press)

    def press(self) -> None:
        sim = wx.UIActionSimulator()
        sim.KeyDown(wx.WXK_CONTROL)
        sim.Char(ord("S"), wx.MOD_CONTROL)
        sim.KeyUp(wx.WXK_CONTROL)
        wx.CallLater(400, self.done)

    def done(self) -> None:
        print(f"variant {VARIANT}: label={self.item.GetItemLabel()!r} "
              f"accel={self.item.GetAccel() is not None} menu_fired={self.fired}")
        self.Close()


app = wx.App(False)
F().Show()
app.MainLoop()
