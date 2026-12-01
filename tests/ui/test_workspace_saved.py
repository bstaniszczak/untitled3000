"""The autosave's "nothing changed" check (``ui/workspace.py`` ``Saved``; no windows)."""

from __future__ import annotations

from untitled3000.core.textfile import TextFormat
from untitled3000.ui.workspace import Saved


def test_saved_compares_texts_by_identity() -> None:
    text = "".join(["unsaved ", "text"])
    a = Saved("{}", {"b": (text, TextFormat())}, {})
    assert a.same_as(Saved("{}", {"b": (text, TextFormat())}, {}))
    # an equal but new text (the tab was edited and edited back) is a change: saved again
    other = "".join(["unsaved ", "text"])
    assert other == text and other is not text
    assert not a.same_as(Saved("{}", {"b": (other, TextFormat())}, {}))
    assert not a.same_as(Saved("{}", {"b": (text, TextFormat("cp1250"))}, {}))
    assert not a.same_as(Saved('{"x": 1}', {"b": (text, TextFormat())}, {}))
    assert not a.same_as(Saved("{}", {}, {}))
    assert not a.same_as(None)
