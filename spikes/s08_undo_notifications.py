"""Spike S8: what do STC modification notifications carry for an undo journal?

Checks (Scintilla 5.0 via wxPython 4.3.2):
* the event text for inserts *and* deletes (``GetText``) and its byte length,
* ``STC_STARTACTION`` marks exactly Scintilla's undo-step boundaries (typing coalescing,
  Begin/EndUndoAction groups, new step after the save point),
* undo/redo notifications: one per action, ``LASTSTEPINUNDOREDO`` on the last one.

Run: ``uv run python spikes/s08_undo_notifications.py``
"""

from __future__ import annotations

import wx
import wx.stc as stc

FLAGS = {
    stc.STC_MOD_INSERTTEXT: "ins",
    stc.STC_MOD_DELETETEXT: "del",
    stc.STC_PERFORMED_USER: "user",
    stc.STC_PERFORMED_UNDO: "undo",
    stc.STC_PERFORMED_REDO: "redo",
    stc.STC_STARTACTION: "START",
    stc.STC_MULTISTEPUNDOREDO: "multi",
    stc.STC_LASTSTEPINUNDOREDO: "LAST",
}


def main() -> None:
    app = wx.App()
    frame = wx.Frame(None)
    ed = stc.StyledTextCtrl(frame)
    ed.SetModEventMask(stc.STC_MOD_INSERTTEXT | stc.STC_MOD_DELETETEXT)
    log: list[str] = []

    def on_mod(evt: stc.StyledTextEvent) -> None:
        mt = evt.GetModificationType()
        names = [n for f, n in FLAGS.items() if mt & f]
        log.append(
            f"{' '.join(names):28} pos={evt.GetPosition():3} len={evt.GetLength():2} "
            f"text={evt.GetString()!r}"
        )

    ed.Bind(stc.EVT_STC_MODIFIED, on_mod)

    def section(title: str) -> None:
        log.append(f"--- {title}")

    def type_chars(s: str) -> None:
        for ch in s:
            ev = wx.KeyEvent(wx.wxEVT_CHAR)
            ev.SetUnicodeKey(ord(ch))
            ev.SetKeyCode(ord(ch))
            ev.SetEventObject(ed)
            ed.ProcessWindowEvent(ev)

    section("SetText + EmptyUndoBuffer")
    ed.SetText("hello")
    ed.EmptyUndoBuffer()
    section("typing 'abż' at end (coalesces into one step?)")
    ed.GotoPos(ed.GetLength())
    type_chars("abż")
    section("move caret to 0, type 'X'")
    ed.GotoPos(0)
    type_chars("X")
    section("group: InsertText x2 inside Begin/EndUndoAction")
    ed.BeginUndoAction()
    ed.InsertText(1, "[")
    ed.InsertText(3, "]")
    ed.EndUndoAction()
    section("backspace x2 at end")
    ed.GotoPos(ed.GetLength())
    ed.DeleteBack()
    ed.DeleteBack()
    section("SetSavePoint, then type 'q' at end")
    ed.SetSavePoint()
    type_chars("q")
    section(f"text now {ed.GetText()!r}; Undo")
    ed.Undo()
    section("Undo (backspaces)")
    ed.Undo()
    section("Undo (group)")
    ed.Undo()
    section("Redo")
    ed.Redo()
    section("type 'Z' right after the restored ']' (after undo: coalesce into older step?)")
    ed.GotoPos(4)
    type_chars("Z")
    section(f"text {ed.GetText()!r}; CanRedo={ed.CanRedo()}; Undo")
    ed.Undo()
    section(f"text {ed.GetText()!r}")
    section("multi-byte: InsertText 'żó' at 0, then DeleteRange(0, 4)")
    ed.InsertText(0, "żó")
    ed.DeleteRange(0, 4)
    section("ReplaceTarget(1..3, 'ABC') (one step: delete + insert)")
    ed.SetTargetRange(1, 3)
    ed.ReplaceTarget("ABC")
    section("Undo")
    ed.Undo()
    section("typing after undo at the end of an older typing step: 'k' at end")
    ed.GotoPos(ed.GetLength())
    type_chars("k")
    print("\n".join(log))
    frame.Destroy()
    app.Destroy()


if __name__ == "__main__":
    main()
