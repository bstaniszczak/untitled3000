"""A tip shown over an open one closes the open one first (ui/editor/tips.py): Scintilla
kept drawing the old text, so the debugger's value replacing the language server's hover
was never seen (Marcin's click test SEC.9, 2026-12-02)."""

from __future__ import annotations

from untitled3000.ui.editor import tips


class _FakeEditor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self.active = False

    def CallTipActive(self) -> bool:
        return self.active

    def CallTipCancel(self) -> None:
        self.calls.append(("cancel", None))
        self.active = False

    def CallTipShow(self, pos: int, text: str) -> None:
        self.calls.append(("show", text))
        self.active = True

    def CallTipSetHighlight(self, start: int, end: int) -> None:
        self.calls.append(("highlight", (start, end)))


def test_a_new_tip_over_an_open_one_closes_it_first() -> None:
    ed = _FakeEditor()
    tips.show(ed, 10, "(variable) l: list")  # type: ignore[arg-type]
    tips.show(ed, 10, "l = [1, 2]\n\n(variable) l: list")  # type: ignore[arg-type]
    assert ed.calls == [
        ("show", "(variable) l: list"),
        ("cancel", None),
        ("show", "l = [1, 2]\n\n(variable) l: list"),
    ]


def test_no_cancel_when_no_tip_is_open_and_empty_text_hides() -> None:
    ed = _FakeEditor()
    tips.show(ed, 3, "x")  # type: ignore[arg-type]
    assert ed.calls == [("show", "x")]
    tips.show(ed, 3, "")  # type: ignore[arg-type]
    assert ed.calls[-1] == ("cancel", None) and not ed.active
