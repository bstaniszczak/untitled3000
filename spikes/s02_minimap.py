"""Spike 2: minimap as a second StyledTextCtrl sharing the document (SetDocPointer).

Measures load, full styling, and keystroke -> paint latency with/without the minimap
on a generated large Python file. Opens a window briefly, then exits by itself.

Run: uv run python spikes/s02_minimap.py [size_mb] [--keep]
     --keep leaves the window open for an interactive look (multi-cursor, minimap click).
"""

from __future__ import annotations

import os
import statistics
import sys
import time

import wx
import wx.stc as stc

KEYWORDS = (
    "False None True and as assert async await break class continue def del elif else "
    "except finally for from global if import in is lambda nonlocal not or pass raise "
    "return try while with yield"
)

CHUNK = '''class Widget{n}(Base):
    """Docstring for widget {n}."""

    def __init__(self, value: int = {n}) -> None:
        self.value = value  # comment {n}
        self.name = "widget-{n}"

    def compute(self, x):
        if x > {n}:
            return [i * 2 for i in range(x) if i % 3 == 0]
        return {{"key": x, "other": 'str'}}

'''


def make_text(size_mb: float) -> str:
    parts: list[str] = []
    total = 0
    n = 0
    target = int(size_mb * 1024 * 1024)
    while total < target:
        s = CHUNK.format(n=n)
        parts.append(s)
        total += len(s)
        n += 1
    return "".join(parts)


def style_python(ed: stc.StyledTextCtrl, size: int) -> None:
    # U3K_NOLEX=1 -> no lexer, to separate lexing cost from rendering cost
    ed.SetLexer(stc.STC_LEX_NULL if os.environ.get("U3K_NOLEX") else stc.STC_LEX_PYTHON)
    ed.SetKeyWords(0, KEYWORDS)
    face = "Consolas"
    ed.StyleSetSpec(stc.STC_STYLE_DEFAULT, f"face:{face},size:{size},fore:#d4d4d4,back:#1e1e1e")
    ed.StyleClearAll()
    spec = {
        stc.STC_P_COMMENTLINE: "fore:#6a9955",
        stc.STC_P_NUMBER: "fore:#b5cea8",
        stc.STC_P_STRING: "fore:#ce9178",
        stc.STC_P_CHARACTER: "fore:#ce9178",
        stc.STC_P_WORD: "fore:#569cd6",
        stc.STC_P_TRIPLEDOUBLE: "fore:#6a9955",
        stc.STC_P_CLASSNAME: "fore:#4ec9b0",
        stc.STC_P_DEFNAME: "fore:#dcdcaa",
        stc.STC_P_OPERATOR: "fore:#d4d4d4",
    }
    for st, s in spec.items():
        ed.StyleSetSpec(st, s)


class Frame(wx.Frame):
    def __init__(self, text: str) -> None:
        super().__init__(None, title="spike minimap", size=(1400, 900))
        self.text = text
        sizer = wx.BoxSizer(wx.HORIZONTAL)
        self.ed = stc.StyledTextCtrl(self)
        self.mm = stc.StyledTextCtrl(self, size=(140, -1))
        sizer.Add(self.ed, 1, wx.EXPAND)
        sizer.Add(self.mm, 0, wx.EXPAND)
        self.SetSizer(sizer)
        style_python(self.ed, 11)
        self.ed.SetTechnology(stc.STC_TECHNOLOGY_DIRECTWRITE)
        self.ed.SetIdleStyling(int(os.environ.get("U3K_IDLE", stc.STC_IDLESTYLING_ALL)))
        self.results: dict[str, object] = {}
        wx.CallLater(300, self.run)

    def keystroke_bench(self, label: str, n: int = 60) -> None:
        ed = self.ed
        ed.GotoPos(ed.PositionFromLine(ed.GetLineCount() // 2))
        times = []
        for _ in range(n):
            t0 = time.perf_counter()
            ed.AddText("x")
            ed.Update()  # force synchronous paint of editor
            if self.mm.IsShown():
                self.mm.Update()
            times.append((time.perf_counter() - t0) * 1000)
        for _ in range(n):
            ed.DeleteBack()
        times.sort()
        self.results[label] = {
            "median_ms": round(statistics.median(times), 2),
            "p95_ms": round(times[int(len(times) * 0.95) - 1], 2),
            "max_ms": round(times[-1], 2),
        }

    def run(self) -> None:
        ed, mm = self.ed, self.mm
        t0 = time.perf_counter()
        ed.SetText(self.text)
        self.results["SetText_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        self.results["lines"] = ed.GetLineCount()
        self.results["bytes"] = ed.GetLength()
        ed.EmptyUndoBuffer()

        t0 = time.perf_counter()
        ed.Update()
        self.results["first_paint_ms"] = round((time.perf_counter() - t0) * 1000, 1)

        self.mm.Hide()
        self.Layout()
        self.keystroke_bench("keystroke_no_minimap")
        self.mm.Show()
        self.Layout()

        # --- attach minimap to shared document ---
        t0 = time.perf_counter()
        doc = ed.GetDocPointer()
        mm.SetDocPointer(doc)
        style_python(mm, 11)  # styles (colours/fonts) are per view
        mm.SetZoom(-10)
        mm.SetReadOnly(True)
        mm.SetUseHorizontalScrollBar(False)
        mm.SetUseVerticalScrollBar(False)
        mm.SetMarginWidth(1, 0)
        mm.SetCaretWidth(0)
        mm.SetCursor(wx.Cursor(wx.CURSOR_ARROW))
        mm.Update()
        self.results["minimap_attach_ms"] = round((time.perf_counter() - t0) * 1000, 1)

        # Shared doc correctness: edit in main must appear in minimap; read-only on mm view
        # must not make the doc read-only for the main view (ReadOnly is a document flag!).
        self.results["main_readonly_after_mm_readonly"] = ed.GetReadOnly()
        mm.SetReadOnly(False)
        ed.InsertText(0, "# hello\n")
        self.results["shared_text_ok"] = mm.GetLine(0) == "# hello\n"
        ed.DeleteRange(0, 8)
        self.results["mm_lines_on_screen"] = mm.LinesOnScreen()

        self.keystroke_bench("keystroke_with_minimap")

        # Full styling cost (worst case: jump to end of a file never styled)
        t0 = time.perf_counter()
        ed.Colourise(0, -1)
        self.results["full_colourise_ms"] = round((time.perf_counter() - t0) * 1000, 1)

        # Scroll jump to end + paint both
        t0 = time.perf_counter()
        ed.ScrollToLine(ed.GetLineCount() - 1)
        mm.ScrollToLine(ed.GetLineCount() - 1)
        ed.Update()
        mm.Update()
        self.results["jump_end_paint_ms"] = round((time.perf_counter() - t0) * 1000, 1)

        for k, v in self.results.items():
            print(f"{k:35} {v}")
        if KEEP_OPEN:
            # Interactive peek: multi-cursor on, minimap click scrolls the editor.
            ed.SetMultipleSelection(True)
            ed.SetAdditionalSelectionTyping(True)
            ed.SetMultiPaste(stc.STC_MULTIPASTE_EACH)
            ed.SetMarginType(0, stc.STC_MARGIN_NUMBER)
            ed.SetMarginWidth(0, ed.TextWidth(stc.STC_STYLE_LINENUMBER, "_9999999"))
            ed.GotoLine(0)
            mm.Bind(wx.EVT_CHAR, lambda e: None)  # swallow typing (no SetReadOnly!)
            mm.Bind(wx.EVT_KEY_DOWN, lambda e: None)

            def on_mm_click(e: wx.MouseEvent) -> None:
                line = mm.LineFromPosition(mm.PositionFromPoint(e.GetPosition()))
                ed.SetFirstVisibleLine(max(0, line - ed.LinesOnScreen() // 2))
                ed.SetFocus()

            mm.Bind(wx.EVT_LEFT_DOWN, on_mm_click)
            self.SetTitle("Untitled 3000 — spike preview (editor + minimap)")
            return
        mm.SetDocPointer(None)  # detach before destroy (refcount sanity)
        wx.CallLater(200, self.Close)


KEEP_OPEN = "--keep" in sys.argv


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--keep"]
    size_mb = float(args[0]) if args else 10.0
    app = wx.App(False)
    t0 = time.perf_counter()
    text = make_text(size_mb)
    print(f"generated {len(text) / 1e6:.1f} MB in {(time.perf_counter() - t0) * 1000:.0f} ms")
    f = Frame(text)
    f.Show()
    app.MainLoop()


if __name__ == "__main__":
    main()
