"""Editor theme → xterm.js theme (no wx).

The terminal takes background, foreground, caret and selection from the editor theme; the
16 ANSI colours come from the theme's optional ``terminal_<name>`` keys (``terminal_red``,
``terminal_bright_blue`` …), else from a dark or light default palette.
"""

from __future__ import annotations

from typing import Any

from untitled3000.core.theme import Theme

ANSI_NAMES = (
    "black",
    "red",
    "green",
    "yellow",
    "blue",
    "magenta",
    "cyan",
    "white",
)
# VS Code's terminal defaults (dark / light)
DARK = (
    "#000000",
    "#cd3131",
    "#0dbc79",
    "#e5e510",
    "#2472c8",
    "#bc3fbc",
    "#11a8cd",
    "#e5e5e5",
    "#666666",
    "#f14c4c",
    "#23d18b",
    "#f5f543",
    "#3b8eea",
    "#d670d6",
    "#29b8db",
    "#e5e5e5",
)
LIGHT = (
    "#000000",
    "#cd3131",
    "#107c10",
    "#949800",
    "#0451a5",
    "#bc05bc",
    "#0598bc",
    "#555555",
    "#666666",
    "#cd3131",
    "#14ce14",
    "#b5ba00",
    "#0451a5",
    "#bc05bc",
    "#0598bc",
    "#a5a5a5",
)


def xterm_theme(theme: Theme) -> dict[str, Any]:
    """The ``ITheme`` object of xterm.js for ``theme``."""
    dark = bool(getattr(theme, "dark", True))
    palette = DARK if dark else LIGHT
    bg = theme.color("terminal_background", theme.color("background", "#1e1f22"))
    fg = theme.color("terminal_foreground", theme.color("foreground", "#d4d4d4"))
    out: dict[str, Any] = {
        "background": bg,
        "foreground": fg,
        "cursor": theme.color("terminal_cursor", theme.color("caret", fg)),
        "cursorAccent": bg,
        "selectionBackground": theme.color(
            "terminal_selection", theme.color("selection", "#264f78")
        ),
    }
    for i, name in enumerate(ANSI_NAMES):
        out[name] = theme.color(f"terminal_{name}", palette[i])
        key = "bright" + name.capitalize()
        out[key] = theme.color(f"terminal_bright_{name}", palette[8 + i])
    return out
