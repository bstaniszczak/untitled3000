"""Dockerfile highlighting: the bash lexer with the Dockerfile instructions as keywords."""

from __future__ import annotations

from typing import Any

import wx
import wx.stc as stc

from untitled3000.core.paths import package_data_dir
from untitled3000.core.theme import load_theme
from untitled3000.ui.editor import styling

DOCKERFILE = (
    "# syntax=docker/dockerfile:1\n"
    "FROM python:3.12-slim AS base\n"
    "ENV APP_HOME=/app\n"
    'RUN pip install -r "$APP_HOME/requirements.txt" \\\n'
    "    && echo done\n"
    'CMD ["python", "manage.py"]\n'
)


def test_dockerfile_instructions_comments_and_strings(wx_app: Any) -> None:
    frame = wx.Frame(None)
    try:
        ed = stc.StyledTextCtrl(frame)
        theme = load_theme(package_data_dir() / "themes" / "untitled-dark.jsonc")
        styling.apply_syntax(ed, theme, "dockerfile")
        ed.SetText(DOCKERFILE)
        ed.Colourise(0, -1)

        def style(word: str, nth: int = 0) -> int:
            pos = -1
            for _ in range(nth + 1):
                pos = DOCKERFILE.index(word, pos + 1)
            return ed.GetStyleAt(len(DOCKERFILE[:pos].encode("utf-8")))

        assert ed.GetLexer() == stc.STC_LEX_BASH
        assert style("# syntax") == stc.STC_SH_COMMENTLINE
        for word in ("FROM", "ENV", "RUN", "CMD"):
            assert style(word) == stc.STC_SH_WORD, word
        assert style('"$APP_HOME') == stc.STC_SH_STRING
        assert style('"python"') == stc.STC_SH_STRING
    finally:
        frame.Destroy()
