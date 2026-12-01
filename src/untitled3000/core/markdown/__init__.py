"""Markdown preview engine (wx-free): render, link classification, preview assets.

The UI loads ``shell_url()`` once into a WebView and then drives it with
``script_call("U3K.setDocument", render(text, base_dir=...).payload(key=...))`` etc.
Contract and JS API: ``docs/dev/markdown-preview.md``.
"""

from __future__ import annotations

from untitled3000.core.markdown.assets import (
    CSS_VARS,
    is_shell_url,
    preview_dir,
    script_call,
    shell_path,
    shell_url,
    theme_vars,
)
from untitled3000.core.markdown.links import (
    MARKDOWN_SUFFIXES,
    LinkKind,
    LinkTarget,
    classify_link,
    is_network_path,
    network_prompt,
    settle_directory,
)
from untitled3000.core.markdown.render import (
    Heading,
    Rendered,
    RenderOptions,
    filter_raw_html,
    render,
    slugify,
    toggle_task,
)

__all__ = [
    "CSS_VARS",
    "MARKDOWN_SUFFIXES",
    "Heading",
    "LinkKind",
    "LinkTarget",
    "RenderOptions",
    "Rendered",
    "classify_link",
    "filter_raw_html",
    "is_network_path",
    "is_shell_url",
    "network_prompt",
    "preview_dir",
    "render",
    "script_call",
    "settle_directory",
    "shell_path",
    "shell_url",
    "slugify",
    "theme_vars",
    "toggle_task",
]
