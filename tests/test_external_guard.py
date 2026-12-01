"""Architecture guard: only ``ui/external.py`` calls ``wx.LaunchDefaultBrowser``.

Everything else opens links through ``ui.external.open_external``, which lets only
http / https / mailto through (``core/external_urls.py``) — the system would start a
program for a ``file:`` URL, a UNC path or another scheme.
"""

from __future__ import annotations

import re
from pathlib import Path

import untitled3000

SRC = Path(untitled3000.__file__).parent
ALLOWED = {SRC / "ui" / "external.py"}
# a call or a reference (``f = wx.LaunchDefaultBrowser``), not a mention in a docstring
CALL = re.compile(r"(?<![`\w])(?:wx\.)?LaunchDefaultBrowser\b(?!``)")
WEBBROWSER = re.compile(r"^\s*(?:import webbrowser|from webbrowser import)", re.MULTILINE)


def _code_lines(text: str) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for no, line in enumerate(text.splitlines(), 1):
        code = line.split("#", 1)[0]
        if CALL.search(code) and "``" not in code:
            out.append((no, line.strip()))
    return out


def test_only_ui_external_launches_the_browser() -> None:
    offenders: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        if path in ALLOWED:
            continue
        text = path.read_text(encoding="utf-8")
        rel = path.relative_to(SRC).as_posix()
        offenders += [f"{rel}:{no}: {line}" for no, line in _code_lines(text)]
        if WEBBROWSER.search(text):
            offenders.append(f"{rel}: imports webbrowser")
    assert not offenders, (
        "open links with untitled3000.ui.external.open_external (http/https/mailto only):\n"
        + "\n".join(offenders)
    )


def test_guard_sees_a_raw_call() -> None:
    assert _code_lines("    wx.LaunchDefaultBrowser(url)\n")
    assert _code_lines("go = wx.LaunchDefaultBrowser\n")
    assert not _code_lines('    """Uses ``wx.LaunchDefaultBrowser`` underneath."""\n')
