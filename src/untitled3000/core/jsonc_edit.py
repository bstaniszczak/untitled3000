"""Edit JSONC text in place: set a member of an object, append items to a list.

User files (settings, keymaps) carry the user's comments and layout, so imports must not
re-serialise them. These helpers parse the text into a tree of *spans* (start / end offsets
of every value, key and comma), then splice new text in:

* :func:`set_member` replaces the value at a key path everywhere it is set (nested objects
  and, at the top level, dotted keys such as ``"editor.font_size"``), or inserts the member
  into the deepest existing object along the path (``"editor": {…}`` gets ``"font_size"``).
* :func:`append_items` adds items at the end of a top-level list (a keymap).

Inserted lines take the indentation of their siblings. Comments, blank lines and the order
of everything else are kept byte for byte. The syntax accepted is that of :mod:`jsonc`
(``//`` and ``/* */`` comments, trailing commas).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from untitled3000.core import jsonc

_NUMBER = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
_LITERALS = ("true", "false", "null")


@dataclass
class Node:
    """A JSON value in the text: ``text[start:end]`` is its source."""

    kind: str  # "object" | "array" | "scalar"
    start: int
    end: int
    members: list[Member] = field(default_factory=list)  # objects
    items: list[Item] = field(default_factory=list)  # arrays


@dataclass
class Member:
    key: str
    key_start: int
    value: Node
    comma: int | None = None  # offset of the comma after the value, if any


@dataclass
class Item:
    value: Node
    comma: int | None = None


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.i = 0

    def error(self, msg: str) -> jsonc.JsoncError:
        line = self.text.count("\n", 0, self.i) + 1
        col = self.i - (self.text.rfind("\n", 0, self.i) + 1) + 1
        return jsonc.JsoncError(msg, line, col)

    def skip(self) -> None:
        """Skip whitespace and comments."""
        t, n = self.text, len(self.text)
        while self.i < n:
            c = t[self.i]
            if c.isspace() or c == "﻿":
                self.i += 1
            elif t.startswith("//", self.i):
                j = t.find("\n", self.i)
                self.i = n if j == -1 else j
            elif t.startswith("/*", self.i):
                j = t.find("*/", self.i + 2)
                if j == -1:
                    raise self.error("unterminated block comment")
                self.i = j + 2
            else:
                return

    def value(self) -> Node:
        self.skip()
        if self.i >= len(self.text):
            raise self.error("value expected")
        c = self.text[self.i]
        if c == "{":
            return self.obj()
        if c == "[":
            return self.arr()
        start = self.i
        if c == '"':
            self.string()
            return Node("scalar", start, self.i)
        for lit in _LITERALS:
            if self.text.startswith(lit, self.i):
                self.i += len(lit)
                return Node("scalar", start, self.i)
        m = _NUMBER.match(self.text, self.i)
        if m:
            self.i = m.end()
            return Node("scalar", start, self.i)
        raise self.error(f"unexpected character {c!r}")

    def string(self) -> str:
        t = self.text
        start = self.i
        self.i += 1
        while self.i < len(t):
            c = t[self.i]
            if c == "\\":
                self.i += 2
                continue
            if c == '"':
                self.i += 1
                try:
                    return json.loads(t[start : self.i], strict=False)
                except json.JSONDecodeError:
                    raise self.error("bad string") from None
            self.i += 1
        raise self.error("unterminated string")

    def obj(self) -> Node:
        node = Node("object", self.i, -1)
        self.i += 1
        while True:
            self.skip()
            if self.i >= len(self.text):
                raise self.error("'}' expected")
            if self.text[self.i] == "}":
                self.i += 1
                node.end = self.i
                return node
            if self.text[self.i] != '"':
                raise self.error("member name expected")
            key_start = self.i
            key = self.string()
            self.skip()
            if not self.text.startswith(":", self.i):
                raise self.error("':' expected")
            self.i += 1
            member = Member(key, key_start, self.value())
            node.members.append(member)
            self.skip()
            if self.text.startswith(",", self.i):
                member.comma = self.i
                self.i += 1
            elif not self.text.startswith("}", self.i):
                raise self.error("',' or '}' expected")

    def arr(self) -> Node:
        node = Node("array", self.i, -1)
        self.i += 1
        while True:
            self.skip()
            if self.i >= len(self.text):
                raise self.error("']' expected")
            if self.text[self.i] == "]":
                self.i += 1
                node.end = self.i
                return node
            item = Item(self.value())
            node.items.append(item)
            self.skip()
            if self.text.startswith(",", self.i):
                item.comma = self.i
                self.i += 1
            elif not self.text.startswith("]", self.i):
                raise self.error("',' or ']' expected")


def parse(text: str) -> Node | None:
    """Span tree of the text's single value; ``None`` for an empty (or comment-only) text."""
    p = _Parser(text)
    p.skip()
    if p.i >= len(text):
        return None
    node = p.value()
    p.skip()
    if p.i < len(text):
        raise p.error("end of text expected")
    return node


def dumps_inline(value: Any) -> str:
    """Compact one-line JSON (``[80, 120]``, ``{"a": 1}``), non-ASCII kept."""
    return json.dumps(value, ensure_ascii=False)


# -- helpers -----------------------------------------------------------------------------------
def _line_start(text: str, pos: int) -> int:
    return text.rfind("\n", 0, pos) + 1


def _indent_at(text: str, pos: int) -> str:
    start = _line_start(text, pos)
    m = re.match(r"[ \t]*", text[start:pos])
    return m.group(0) if m else ""


def _after_line_comment(text: str, pos: int) -> int:
    """``pos`` moved past trailing spaces and a ``// comment`` on the same line, if the rest
    of that line holds nothing else; else ``pos`` unchanged."""
    m = re.compile(r"[ \t]*(?://[^\n]*)?(?=\r?\n|$)").match(text, pos)
    if m is None:
        return pos
    end = m.end()
    return end - 1 if text.startswith("\r\n", end - 1) else end


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _child_indent(text: str, container: Node, siblings: Sequence[int]) -> str:
    if siblings:
        return _indent_at(text, siblings[0])
    return _indent_at(text, container.start) + "  "


@dataclass(frozen=True)
class _Entry:
    body: str  # JSON source; "\n" starts a new line at the entry's indentation
    note: str | None = None  # trailing "// note" after the entry's comma


def _render(e: _Entry, *, comma: bool, nl: str, indent: str) -> str:
    out = e.body.replace("\n", nl + indent) + ("," if comma else "")
    return out + (f" // {e.note}" if e.note else "")


def _insert_entries(
    text: str, container: Node, siblings: list[tuple[int, int, int | None]], entries: list[_Entry]
) -> str:
    """Insert ``entries`` at the end of ``container``, each on its own line(s).

    ``siblings`` = (first offset, value end, comma offset) of existing members / items. The
    last new entry gets a comma only when the existing last one had one (file style).
    """
    nl = _newline(text)
    indent = _child_indent(text, container, [s[0] for s in siblings])
    parent_indent = _indent_at(text, container.start)
    if siblings:
        _first, last_end, last_comma = siblings[-1]
        trailing = last_comma is not None
        out = text
        if last_comma is None:
            out = out[:last_end] + "," + out[last_end:]
            pos = last_end + 1
        else:
            pos = last_comma + 1
        pos = _after_line_comment(out, pos)
        n = len(entries)
        block = "".join(
            nl + indent + _render(e, comma=trailing or i < n - 1, nl=nl, indent=indent)
            for i, e in enumerate(entries)
        )
        rest_of_line = out[pos : out.find("\n", pos) if "\n" in out[pos:] else len(out)]
        if rest_of_line.strip():  # e.g. the closing bracket of a one-line object
            block += nl + parent_indent
        return out[:pos] + block + out[pos:]
    # empty container: the entries on their own lines between the brackets
    open_end = container.start + 1
    close = container.end - 1
    block = "".join(nl + indent + _render(e, comma=True, nl=nl, indent=indent) for e in entries)
    if "\n" in text[open_end:close]:
        # keep what is inside (comments): insert after the opening bracket's line
        pos = _after_line_comment(text, open_end)
        return text[:pos] + block + text[pos:]
    return text[:open_end] + block + nl + parent_indent + text[close:]


# -- objects -----------------------------------------------------------------------------------
def find_values(text: str, path: Sequence[str]) -> list[Node]:
    """Every value node that sets ``path`` (nested keys; at the top level also dotted keys)."""
    root = parse(text)
    if root is None or root.kind != "object":
        return []
    return _find(root, list(path), top=True)


def _find(node: Node, path: list[str], *, top: bool) -> list[Node]:
    out: list[Node] = []
    for m in node.members:
        if m.key == path[0]:
            if len(path) == 1:
                out.append(m.value)
            elif m.value.kind == "object":
                out.extend(_find(m.value, path[1:], top=False))
        elif top and "." in m.key:
            parts = m.key.split(".")
            if parts == path[: len(parts)]:
                rest = path[len(parts) :]
                if not rest:
                    out.append(m.value)
                elif m.value.kind == "object":
                    out.extend(_find(m.value, rest, top=False))
    return out


def _empty_root(text: str, brackets: str) -> str:
    nl = _newline(text)
    base = text if not text or text.endswith("\n") else text + nl
    return base + brackets[0] + nl + brackets[1] + nl


def _nested_entry(path: list[str], value: Any, note: str | None) -> _Entry:
    """``"a": {\\n  "b": value, // note\\n}`` for path ``[a, b]`` (one line for one key)."""
    if len(path) == 1:
        return _Entry(f"{dumps_inline(path[0])}: {dumps_inline(value)}", note)
    lines = [f"{'  ' * i}{dumps_inline(k)}: {{" for i, k in enumerate(path[:-1])]
    inner = f"{'  ' * (len(path) - 1)}{dumps_inline(path[-1])}: {dumps_inline(value)},"
    lines.append(inner + (f" // {note}" if note else ""))
    lines += [f"{'  ' * i}}}" + ("," if i else "") for i in range(len(path) - 2, -1, -1)]
    return _Entry("\n".join(lines))


def set_member(text: str, path: Sequence[str], value: Any, *, note: str | None = None) -> str:
    """``text`` with the setting at ``path`` set to ``value``.

    Existing occurrences are replaced (all of them, so a nested and a dotted spelling never
    disagree); otherwise the member is added to the deepest existing object along the path,
    with ``note`` as a trailing ``//`` comment. An empty text becomes ``{ … }``.
    """
    path = list(path)
    if not path:
        raise ValueError("empty path")
    root = parse(text)
    if root is None:
        text = _empty_root(text, "{}")
        root = parse(text)
        assert root is not None
    if root.kind != "object":
        raise jsonc.JsoncError("the file must contain an object", 1, 1)
    hits = _find(root, path, top=True)
    if hits:
        encoded = dumps_inline(value)
        for node in sorted(hits, key=lambda n: n.start, reverse=True):
            text = text[: node.start] + encoded + text[node.end :]
        return text
    # insert into the deepest object along the (nested) path
    node = root
    depth = 0
    while depth < len(path) - 1:
        nxt = next((m.value for m in reversed(node.members) if m.key == path[depth]), None)
        if nxt is None or nxt.kind != "object":
            break
        node = nxt
        depth += 1
    siblings = [(m.key_start, m.value.end, m.comma) for m in node.members]
    return _insert_entries(text, node, siblings, [_nested_entry(path[depth:], value, note)])


# -- arrays ------------------------------------------------------------------------------------
def append_items(text: str, items: Sequence[str], *, header: str | None = None) -> str:
    """``text`` (a top-level list) with ``items`` (JSON source, one line each) appended.

    ``header`` becomes a ``//`` comment line before the new items. An empty text becomes
    ``[ … ]``.
    """
    if not items:
        return text
    root = parse(text)
    if root is None:
        text = _empty_root(text, "[]")
        root = parse(text)
        assert root is not None
    if root.kind != "array":
        raise jsonc.JsoncError("the file must contain a list", 1, 1)
    entries = [_Entry(i) for i in items]
    if header:
        entries[0] = _Entry(f"// {header}\n{items[0]}")
    siblings = [(it.value.start, it.value.end, it.comma) for it in root.items]
    return _insert_entries(text, root, siblings, entries)


def append_to_list(text: str, path: Sequence[str], items: Sequence[str]) -> tuple[str, int]:
    """``text`` (an object) with ``items`` (JSON source; ``\n`` starts a new line at the
    item's indentation) appended to the list at ``path`` (e.g. ``["configurations"]`` of a
    launch.json), and the offset where the first new item starts. Raises
    :class:`~untitled3000.core.jsonc.JsoncError` when there is no such list."""
    if not items:
        return text, len(text)
    hits = [n for n in find_values(text, path) if n.kind == "array"]
    if not hits:
        raise jsonc.JsoncError(f'no "{".".join(path)}" list in the file', 1, 1)
    node = hits[-1]
    siblings = [(it.value.start, it.value.end, it.comma) for it in node.items]
    out = _insert_entries(text, node, siblings, [_Entry(i) for i in items])
    first = items[0].split("\n", 1)[0]
    start = out.find(first, siblings[-1][1] if siblings else node.start)
    return out, max(start, 0)
