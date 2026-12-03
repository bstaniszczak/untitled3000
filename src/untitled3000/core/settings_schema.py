"""The settings schema: every setting with its default, JSON type and description.

**The description walker** (:func:`walk_default_settings`) reads ``default_settings.jsonc``
line by line — the one place the trailing ``// description`` comments are parsed. Line
rules: ``"key": {`` (an object over several lines) opens an object, ``}`` closes it,
``// --- x ---`` starts a section, and the text after ``//`` on a key's line is its
comment. The top-level ``"syntax"`` block (per-syntax defaults) is skipped. Every key line
gives a :class:`DocLine` (also the lines that open an object: their comment describes the
object). The generated settings reference (``tools/gen_docs.py``) takes its rows from
:func:`settings_rows`.

Pure functions, no wx, no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from dataclasses import dataclass

_KEY_LINE = re.compile(r'^\s*"(?P<key>[^"]+)"\s*:\s*(?P<rest>.*)$')


@dataclass(frozen=True, slots=True)
class DocLine:
    """A key line of the default settings file."""

    path: tuple[str, ...]  # the key's segments (``("lsp", "servers", "ruff", "command")``)
    comment: str  # the trailing ``// …`` text ("" without one)
    section: str  # the ``// --- x ---`` heading above it ("" before the first one)
    opens: bool  # the line opens an object written over several lines (``"key": {``)

    @property
    def key(self) -> str:
        return ".".join(self.path)


def walk_default_settings(text: str) -> list[DocLine]:
    """Every key line of the default settings file ``text``, in file order (see the module
    docs for the line rules)."""
    stack: list[str] = []
    out: list[DocLine] = []
    section = ""
    skip_depth = 0  # >0 while inside the "syntax" block
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("// ---"):
            section = line.strip("/ -")
            continue
        m = _KEY_LINE.match(raw)
        if m:
            key, rest = m.group("key"), m.group("rest")
            opens = rest.startswith("{") and not rest.split("//")[0].rstrip(", ").endswith("}")
            if skip_depth or (not stack and key == "syntax"):
                if opens:
                    skip_depth += 1
                continue
            comment = rest.split("//", 1)[1].strip() if "//" in rest else ""
            out.append(DocLine((*stack, key), comment, section, opens))
            if opens:
                stack.append(key)
            continue
        if line.startswith("}"):
            if skip_depth:
                skip_depth -= 1
            elif stack:
                stack.pop()
    return out


def settings_rows(text: str, values: Collection[str]) -> list[tuple[str, str, str]]:
    """``(dotted key, comment, section)`` for every setting of the settings reference, in
    file order: the key lines that do not open an object and name a key of ``values`` (the
    flattened default tree's keys) or an object above some of them."""
    rows: list[tuple[str, str, str]] = []
    for d in walk_default_settings(text):
        if d.opens:
            continue
        full = d.key
        if full in values or any(v.startswith(full + ".") for v in values):
            rows.append((full, d.comment, d.section))
    return rows
