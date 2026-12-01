"""The icons of plugin tree views (``api.TREE_ICONS``): small SVG drawings, rendered by wx
for the display's scale (sharp on high-DPI screens) in colours that suit the theme (a set
for dark themes, one for light ones).

:func:`bundles` returns one ``wx.BitmapBundle`` per icon, in :data:`TREE_ICONS` order (the
image index of an icon is its position), cached per theme kind."""

from __future__ import annotations

from functools import cache

import wx

from untitled3000.core.tree_view import TREE_ICONS

#: colour roles → (dark theme, light theme)
_COLOURS: dict[str, tuple[str, str]] = {
    "fg": ("#c5c5c5", "#424242"),
    "blue": ("#75beff", "#1a73d9"),
    "yellow": ("#dcb67a", "#b8862f"),
    "orange": ("#ee9d28", "#c66a00"),
    "purple": ("#c09ae0", "#7b3fb5"),
    "green": ("#89d185", "#2f8a2b"),
    "red": ("#f48771", "#d1242f"),
    "teal": ("#4ec9b0", "#1a8a73"),
}

# 16 x 16, stroke drawings; {c} = the icon's colour, {fg} = the neutral one
_S = 'fill="none" stroke="{c}" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round"'
_SVG: dict[str, tuple[str, str]] = {
    "folder": (
        "yellow",
        '<path d="M1.5 3.5h4.5l1.5 1.5h7v8.5h-13z" fill="{c}" stroke="{c}" '
        'stroke-width="1" stroke-linejoin="round"/>',
    ),
    "file": (
        "fg",
        f'<path d="M3.5 1.5h6l3 3v10h-9z M9.5 1.5v3h3" {_S}/>',
    ),
    "database": (
        "blue",
        f'<ellipse cx="8" cy="3.5" rx="5" ry="2" {_S}/>'
        f'<path d="M3 3.5v9c0 1.1 2.2 2 5 2s5-.9 5-2v-9 M3 8c0 1.1 2.2 2 5 2s5-.9 5-2" {_S}/>',
    ),
    "schema": (
        "teal",
        f'<rect x="1.5" y="2" width="8" height="5" rx="1" {_S}/>'
        f'<rect x="6.5" y="9" width="8" height="5" rx="1" {_S}/>'
        f'<path d="M4 7v4.5h2.5" {_S}/>',
    ),
    "server": (
        "fg",
        f'<rect x="2" y="2" width="12" height="5" rx="1" {_S}/>'
        f'<rect x="2" y="9" width="12" height="5" rx="1" {_S}/>'
        '<circle cx="4.75" cy="4.5" r=".9" fill="{c}"/><circle cx="4.75" cy="11.5" r=".9" '
        'fill="{c}"/>',
    ),
    "table": (
        "blue",
        '<rect x="1.5" y="2.5" width="13" height="3.5" fill="{c}" opacity=".55"/>'
        f'<rect x="1.5" y="2.5" width="13" height="11" rx="1" {_S}/>'
        f'<path d="M1.5 6h13 M1.5 9.75h13 M6 6v7.5 M10.5 6v7.5" {_S}/>',
    ),
    "view": (
        "teal",
        f'<rect x="1.5" y="2.5" width="13" height="11" rx="1" {_S}/>'
        f'<path d="M3.5 8c1.2-2 2.7-3 4.5-3s3.3 1 4.5 3c-1.2 2-2.7 3-4.5 3s-3.3-1-4.5-3z" {_S}/>'
        '<circle cx="8" cy="8" r="1.3" fill="{c}"/>',
    ),
    "column": (
        "blue",
        '<rect x="5" y="1.5" width="6" height="3.5" fill="{c}" opacity=".55"/>'
        f'<rect x="5" y="1.5" width="6" height="13" rx="1" {_S}/>'
        f'<path d="M5 5h6 M5 8.25h6 M5 11.5h6" {_S}/>',
    ),
    "key": (
        "yellow",
        f'<circle cx="5" cy="8" r="3" {_S}/><path d="M8 8h6.5 M12 8v2.5 M14.5 8v2" {_S}/>',
    ),
    "index": (
        "purple",
        f'<path d="M7 3.5h7.5 M7 8h5.5 M7 12.5h3.5 M3.5 2.5v11 M1.5 11.5l2 2 2-2" {_S}/>',
    ),
    "sequence": (
        "green",
        '<rect x="2" y="10" width="3" height="4" fill="{c}"/>'
        '<rect x="6.5" y="6.5" width="3" height="7.5" fill="{c}"/>'
        '<rect x="11" y="2" width="3" height="12" fill="{c}"/>',
    ),
    "function": (
        "purple",
        f'<path d="M11.5 2.2c-1.6-.5-2.9.2-3.2 1.8L6.7 12.2c-.3 1.6-1.6 2.3-3.2 1.8 '
        f'M4.5 6.5h6" {_S} stroke-width="1.4"/>',
    ),
    "trigger": (
        "orange",
        '<path d="M9.5 1.5 3.5 9h4l-1 5.5 6-7.5h-4z" fill="{c}" stroke="{c}" '
        'stroke-width=".8" stroke-linejoin="round"/>',
    ),
    "user": (
        "fg",
        f'<circle cx="8" cy="5" r="2.8" {_S}/>'
        f'<path d="M2.5 14.5c.4-3 2.6-4.8 5.5-4.8s5.1 1.8 5.5 4.8" {_S}/>',
    ),
    "lock": (
        "yellow",
        '<rect x="3" y="7" width="10" height="7.5" rx="1" fill="{c}"/>'
        f'<path d="M5 7V5a3 3 0 0 1 6 0v2" {_S} stroke-width="1.4"/>',
    ),
    "signal": (
        "green",
        f'<path d="M1 11.5h3v-7h4v7h4v-7h3" {_S}/>',
    ),
    "bus": (
        "green",
        f'<path d="M1 8l2.5-4h9L15 8l-2.5 4h-9z" {_S}/>'
        f'<path d="M6 4l2 8 M10 4 8 12" {_S} stroke-width=".9"/>',
    ),
    "issue": (
        "green",
        f'<circle cx="8" cy="8" r="6" {_S}/><circle cx="8" cy="8" r="1.6" fill="{{c}}"/>',
    ),
    "bug": (
        "red",
        '<ellipse cx="8" cy="9" rx="3.5" ry="4.5" fill="{c}"/>'
        f'<path d="M6 4.5 4.5 2.5 M10 4.5l1.5-2 M4.5 7.5H1.5 M11.5 7.5h3 M4.5 10.5H2 '
        f'M11.5 10.5H14 M5 12.5l-2 2 M11 12.5l2 2" {_S}/>',
    ),
    "task": (
        "blue",
        f'<rect x="2" y="2" width="12" height="12" rx="2" {_S}/>'
        f'<path d="M5 8.2 7.2 10.5 11.2 5.5" {_S} stroke-width="1.5"/>',
    ),
    "warning": (
        "yellow",
        '<path d="M8 1.5 15 14H1z" fill="{c}" stroke="{c}" stroke-linejoin="round"/>'
        '<path d="M8 6v4" stroke="{bg}" stroke-width="1.6" stroke-linecap="round"/>'
        '<circle cx="8" cy="12" r=".95" fill="{bg}"/>',
    ),
    "error": (
        "red",
        '<circle cx="8" cy="8" r="6.5" fill="{c}"/>'
        '<path d="M5.5 5.5l5 5 M10.5 5.5l-5 5" stroke="{bg}" stroke-width="1.6" '
        'stroke-linecap="round"/>',
    ),
    "info": (
        "blue",
        '<circle cx="8" cy="8" r="6.5" fill="{c}"/>'
        '<path d="M8 7.2v4.5" stroke="{bg}" stroke-width="1.6" stroke-linecap="round"/>'
        '<circle cx="8" cy="4.8" r="1" fill="{bg}"/>',
    ),
    "check": (
        "green",
        f'<path d="M2.5 8.5 6 12l7.5-8" {_S} stroke-width="1.8"/>',
    ),
    "circle": (
        "fg",
        f'<circle cx="8" cy="8" r="5.5" {_S}/>',
    ),
    "dot": (
        "fg",
        '<circle cx="8" cy="8" r="3.5" fill="{c}"/>',
    ),
    "star": (
        "yellow",
        '<path d="M8 1.5l1.9 4 4.4.5-3.3 3 .9 4.4L8 11.2 4.1 13.4 5 9 1.7 6l4.4-.5z" '
        'fill="{c}" stroke="{c}" stroke-width=".6" stroke-linejoin="round"/>',
    ),
    "play": (
        "green",
        '<path d="M4.5 2.5v11l9-5.5z" fill="{c}" stroke="{c}" stroke-width=".8" '
        'stroke-linejoin="round"/>',
    ),
}

SIZE = 16  # device-independent pixels


def svg(name: str, *, dark: bool, background: str) -> str:
    """The SVG text of icon ``name`` for a dark or light theme (``background``: the tree's
    background, for the cut-outs of the filled signs)."""
    role, body = _SVG[name]
    pick = 0 if dark else 1
    text = body.replace("{c}", _COLOURS[role][pick]).replace("{fg}", _COLOURS["fg"][pick])
    text = text.replace("{bg}", background)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{SIZE}" height="{SIZE}" '
        f'viewBox="0 0 16 16">{text}</svg>'
    )


@cache
def bundles(dark: bool, background: str) -> tuple[wx.BitmapBundle, ...]:
    """One bundle per name of :data:`TREE_ICONS`, in that order."""
    size = wx.Size(SIZE, SIZE)
    return tuple(
        # the stubs say str, wxPython wants the bytes of the SVG
        wx.BitmapBundle.FromSVG(svg(name, dark=dark, background=background).encode(), size)  # pyright: ignore[reportCallIssue, reportArgumentType]
        for name in TREE_ICONS
    )


def index(name: str | None) -> int:
    """The image index of icon ``name`` (-1: none)."""
    if name is None:
        return -1
    try:
        return TREE_ICONS.index(name)
    except ValueError:
        return -1
