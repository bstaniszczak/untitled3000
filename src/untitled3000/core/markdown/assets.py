"""Preview assets (``data/preview/``) and the theme → CSS-variable mapping for ``setTheme``."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from untitled3000.core.paths import package_data_dir
from untitled3000.core.theme import Theme

# CSS custom properties understood by preview.css (defaults there: dark and light).
CSS_VARS = (
    "--u3k-bg",
    "--u3k-fg",
    "--u3k-muted",
    "--u3k-border",
    "--u3k-link",
    "--u3k-accent",
    "--u3k-code-bg",
    "--u3k-code-fg",
    "--u3k-inline-code-bg",
    "--u3k-quote",
    "--u3k-table-stripe",
    "--u3k-selection",
    "--u3k-mark",
    "--u3k-note",
    "--u3k-tip",
    "--u3k-important",
    "--u3k-warning",
    "--u3k-caution",
    "--u3k-font-family",
    "--u3k-font-size",
    "--u3k-mono-family",
    "--u3k-mono-size",
)

DEFAULT_FONT_FAMILY = '"Segoe UI", system-ui, -apple-system, "Noto Sans", sans-serif'
DEFAULT_MONO_FAMILY = 'Consolas, "Cascadia Mono", "DejaVu Sans Mono", monospace'


def preview_dir() -> Path:
    return package_data_dir() / "preview"


def shell_path() -> Path:
    return preview_dir() / "shell.html"


def shell_url() -> str:
    """``file:///…/data/preview/shell.html`` — what the UI passes to ``WebView.LoadURL``."""
    return shell_path().resolve().as_uri()


def _url_key(url: str) -> str:
    base = url.split("#", 1)[0].split("?", 1)[0]
    base = unquote(base).replace("\\", "/")
    if base.lower().startswith("file://localhost/"):
        base = "file:///" + base[len("file://localhost/") :]
    return base.casefold() if os.name == "nt" else base


def is_shell_url(url: str) -> bool:
    """``url`` is our own preview shell (``shell_url()``; fragment / query ignored, percent
    escapes and — on Windows — case too). A ``shell.html`` anywhere else (say, in a cloned
    repository) is not: it has no CSP and would talk to the editor through the bridge."""
    return bool(url) and _url_key(url) == _url_key(shell_url())


def _font_family(face: str | None, fallback: str) -> str:
    if not face:
        return fallback
    quoted = face if face.startswith(("'", '"')) else json.dumps(face)
    return f"{quoted}, {fallback}"


def _font_size(size: float | str | None) -> str | None:
    if size is None or size == "":
        return None
    if isinstance(size, str):
        return size
    return f"{size:g}pt"


def theme_vars(
    theme: Theme | None,
    *,
    font_family: str | None = None,
    font_size: float | str | None = None,
    mono_family: str | None = None,
    mono_size: float | str | None = None,
) -> dict[str, Any]:
    """The argument object for ``U3K.setTheme``: ``{"dark": bool, "--u3k-…": "value", …}``.

    Colours come from the editor theme (UI keys + a few scopes); keys a theme does not have
    are left out so the dark/light defaults of ``preview.css`` apply. Numeric font sizes are
    points (like ``editor.font_size``); strings are passed through (``"15px"``).
    """
    out: dict[str, Any] = {"dark": True if theme is None else theme.dark}
    if theme is not None:
        ui = theme.ui

        def scope_fg(name: str) -> str | None:
            s = theme.scopes.get(name)
            return s.fg if s is not None else None

        pairs: dict[str, str | None] = {
            "--u3k-bg": ui.get("background"),
            "--u3k-fg": ui.get("foreground"),
            "--u3k-muted": ui.get("popup_detail") or ui.get("gutter_foreground"),
            "--u3k-border": ui.get("popup_border") or ui.get("indent_guide"),
            "--u3k-link": scope_fg("link") or ui.get("palette_match"),
            "--u3k-accent": ui.get("palette_match") or scope_fg("link"),
            "--u3k-code-bg": ui.get("chrome_background") or ui.get("line_highlight"),
            "--u3k-inline-code-bg": ui.get("line_highlight") or ui.get("chrome_background"),
            "--u3k-quote": ui.get("indent_guide") or ui.get("popup_border"),
            "--u3k-table-stripe": ui.get("line_highlight"),
            "--u3k-selection": ui.get("selection"),
            "--u3k-mark": ui.get("find_highlight"),
            "--u3k-note": ui.get("diagnostic_info"),
            "--u3k-tip": scope_fg("inserted"),
            "--u3k-important": scope_fg("keyword2"),
            "--u3k-warning": ui.get("diagnostic_warning"),
            "--u3k-caution": ui.get("diagnostic_error"),
        }
        out.update({k: v for k, v in pairs.items() if v})
    out["--u3k-font-family"] = _font_family(font_family, DEFAULT_FONT_FAMILY)
    out["--u3k-mono-family"] = _font_family(mono_family, DEFAULT_MONO_FAMILY)
    for key, size in (("--u3k-font-size", font_size), ("--u3k-mono-size", mono_size)):
        css = _font_size(size)
        if css:
            out[key] = css
    return out


def script_call(function: str, *args: Any) -> str:
    """JavaScript for ``WebView.RunScript``: ``U3K.setDocument({...})`` with JSON arguments."""
    return f"{function}({', '.join(json.dumps(a, ensure_ascii=False) for a in args)})"
