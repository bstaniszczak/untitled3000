"""Guard: feature code defers work through the Dispatcher, never raw ``wx.CallAfter`` /
``wx.CallLater`` (``ui/deferred.py``: ``post_alive`` / ``later_alive``).

The few legitimate raw calls (the dispatcher's own wake-up, code that runs before an
``Application`` exists) carry a ``# raw wx.CallAfter: <reason>`` comment (``CallLater`` likewise)
on the call's line or on a comment line right above it.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "untitled3000"
RAW = {"CallAfter", "CallLater"}
MARKER = re.compile(r"#\s*raw wx\.(CallAfter|CallLater):\s*\S")


def raw_calls(source: str) -> list[tuple[int, str, bool]]:
    """``(line, name, justified)`` for each ``wx.CallAfter(...)`` / ``wx.CallLater(...)`` call."""
    comments: dict[int, str] = {}
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT:
            comments[tok.start[0]] = tok.string
    lines = source.splitlines()
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr in RAW and _is_wx(f.value):
            ok = _marked(comments.get(f.lineno)) or (
                lines[f.lineno - 2].lstrip().startswith("#") and _marked(comments.get(f.lineno - 1))
            )
            found.append((f.lineno, f.attr, ok))
    return found


def _marked(comment: str | None) -> bool:
    return comment is not None and MARKER.search(comment) is not None


def _is_wx(node: ast.expr) -> bool:
    return isinstance(node, ast.Name) and node.id == "wx"


def test_no_unjustified_raw_wx_deferrals() -> None:
    bad = []
    for path in sorted(SRC.rglob("*.py")):
        for line, name, ok in raw_calls(path.read_text(encoding="utf-8")):
            if not ok:
                bad.append(f"{path.relative_to(SRC.parent)}:{line}: wx.{name}")
    assert not bad, (
        "use the Dispatcher (ui/deferred.post_alive / dispatcher.call_later), or justify with "
        "'# raw wx.CallAfter: <reason>':\n" + "\n".join(bad)
    )


def test_guard_sees_calls_but_not_comments_or_strings() -> None:
    src = (
        '"""wx.CallAfter(x) in a docstring"""\n'
        "# wx.CallLater(1, f)\n"
        "import wx\n"
        "t: wx.CallLater | None = None\n"
        "wx.CallAfter(f)\n"
        "# raw wx.CallLater: because\n"
        "wx.CallLater(1, f)\n"
        "wx.CallAfter(g)  # raw wx.CallAfter: reason\n"
        "wx.CallAfter(h)  # raw wx.CallAfter:\n"
    )
    assert raw_calls(src) == [
        (5, "CallAfter", False),
        (7, "CallLater", True),
        (8, "CallAfter", True),
        (9, "CallAfter", False),
    ]
