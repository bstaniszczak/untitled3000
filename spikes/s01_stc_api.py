"""Spike 1: Scintilla version and multi-selection API availability in wx.stc.

Run: uv run python spikes/s01_stc_api.py
"""

from __future__ import annotations

import wx
import wx.stc as stc

WANTED = [
    # multi-selection core
    "SetMultipleSelection",
    "SetAdditionalSelectionTyping",
    "SetMultiPaste",
    "MultipleSelectAddNext",
    "MultipleSelectAddEach",
    "AddSelection",
    "DropSelectionN",
    "SetMainSelection",
    "RotateSelection",
    "SwapMainAnchorCaret",
    "SetSelectionNStart",
    "GetSelections",
    "SetVirtualSpaceOptions",
    "SetRectangularSelectionModifier",
    "SetMouseSelectionRectangularSwitch",
    "SetAdditionalCaretsBlink",
    "SetAdditionalCaretsVisible",
    "SetTargetWholeDocument",
    "SetSearchFlags",
    "SearchInTarget",
    # rendering / perf
    "SetIdleStyling",
    "SetLayoutCache",
    "SetBufferedDraw",
    "SetTechnology",
    "SetDocPointer",
    "CreateDocument",
    "AddRefDocument",
    "ReleaseDocument",
    "SetZoom",
    "LinesOnScreen",
    "SetFirstVisibleLine",
    # decorations
    "IndicatorFillRange",
    "AnnotationSetText",
    "EOLAnnotationSetText",  # Scintilla 5.0+
    "MarginSetText",
    "MarkerDefine",
    "SetMarginCount",  # 3.7.0+
    "CallTipShow",
    "AutoCompShow",
    "SetRepresentation",
    # Scintilla 5.x only, to confirm absence
    "SetLayoutThreads",
    "SetChangeHistory",
    "SetUndoSelectionHistory",
    "SetElementColour",
    "SetCaretLineFrame",
    "SetSelectionLayer",
]


def main() -> None:
    app = wx.App(False)
    frame = wx.Frame(None)
    ed = stc.StyledTextCtrl(frame)
    print("wx:", wx.version())
    info = stc.StyledTextCtrl.GetLibraryVersionInfo()
    print("Scintilla:", info.ToString())
    for name in WANTED:
        print(f"  {'OK ' if hasattr(ed, name) else '-- '} {name}")

    ed.SetMultipleSelection(True)
    ed.SetAdditionalSelectionTyping(True)
    ed.SetMultiPaste(stc.STC_MULTIPASTE_EACH)

    def sels() -> list[tuple[int, int]]:
        return [
            (ed.GetSelectionNStart(i), ed.GetSelectionNEnd(i)) for i in range(ed.GetSelections())
        ]

    def whole_target() -> None:
        ed.SetTargetStart(0)
        ed.SetTargetEnd(ed.GetLength())

    text = "foo foobar Foo foo\nfoo_x foo\n"

    # Case A: non-empty selection, flags = 0 -> literal match (the Ctrl+D semantics we want)
    ed.SetText(text)
    ed.SetSearchFlags(0)
    whole_target()
    ed.SetSelection(0, 3)
    ed.MultipleSelectAddEach()
    print("A literal, flags=0           :", sels())

    # Case B: non-empty selection, flags = wholeword|case
    ed.SetText(text)
    ed.SetSearchFlags(stc.STC_FIND_WHOLEWORD | stc.STC_FIND_MATCHCASE)
    whole_target()
    ed.SetSelection(0, 3)
    ed.MultipleSelectAddEach()
    print("B wholeword+case             :", sels())

    # Case C: empty selection, flags = 0 -> does Scintilla pick word + whole-word itself?
    ed.SetText(text)
    ed.SetSearchFlags(0)
    whole_target()
    ed.SetSelection(1, 1)
    ed.MultipleSelectAddEach()
    print("C empty caret, flags=0       :", sels())

    # Case D: Ctrl+D semantics: AddNext twice from a selection
    ed.SetText("ab ab ab")
    ed.SetSearchFlags(0)
    whole_target()
    ed.SetSelection(0, 2)
    ed.MultipleSelectAddNext()
    ed.MultipleSelectAddNext()
    print("D AddNext x2                 :", sels())

    # Case E: typing into all carets via AddText-equivalent (CmdKeyExecute not needed):
    # ReplaceSelection only touches main selection; real keyboard typing goes through
    # Scintilla's InsertCharacter which honours additional-selection typing.
    ed.SetText("x x x")
    ed.SetSelection(0, 1)
    ed.AddSelection(2, 3)
    ed.AddSelection(4, 5)
    ed.ReplaceSelection("Y")
    print("E ReplaceSelection (main)    :", repr(ed.GetText()))
    ed.SetText("x x x")
    ed.SetSelection(0, 1)
    ed.AddSelection(2, 3)
    ed.AddSelection(4, 5)
    ed.AddText("Z")  # SCI_ADDTEXT: main only as well
    print("E AddText (main)             :", repr(ed.GetText()))
    ed.SetText("x x x")
    ed.SetSelection(0, 1)
    ed.AddSelection(2, 3)
    ed.AddSelection(4, 5)
    # Simulate a key press: wx.stc processes EVT_CHAR -> AddCharUTF -> InsertCharacter
    ev = wx.KeyEvent(wx.wxEVT_CHAR)
    ev.SetUnicodeKey(ord("Q"))
    ev.SetKeyCode(ord("Q"))
    ev.SetEventObject(ed)
    ed.ProcessWindowEvent(ev)
    print("E simulated EVT_CHAR (all)   :", repr(ed.GetText()))

    # Case F: rectangular selection API
    ed.SetText("abcd\nabcd\nabcd\n")
    ed.SetRectangularSelectionAnchor(1)
    ed.SetRectangularSelectionCaret(ed.PositionFromLine(2) + 3)
    print("F rectangular                :", ed.SelectionIsRectangle(), sels())
    frame.Destroy()
    app.Destroy()


if __name__ == "__main__":
    main()
