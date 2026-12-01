"""Edit JSONC text in place: set a member of an object, append items to a list.

User files (settings, keymaps) carry the user's comments and layout, so imports must not
re-serialise them. These helpers parse the text into a tree of *spans* (start / end offsets
of every value, key and comma), then splice new text in:

* :func:`set_member` replaces the value at a key path everywhere it is set (nested objects
  and, at the top level, dotted keys such as ``"editor.font_size"``), or inserts the member
  into the deepest existing object along the path (``"editor": {…}`` gets ``"font_size"``).
* :func:`remove_member` removes every member that sets a key path (with its comma and a
  trailing comment on its line; a member alone on its lines takes those lines along).
* :func:`append_items` adds items at the end of a top-level list (a keymap).

``within`` (``set_member`` / ``remove_member``): the key path of an object that plays the
top level — ``("settings",)`` of a ``project.json``, whose dotted keys count like those of
a settings file; ``set_member`` creates it when missing.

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


_LINE_REST = re.compile(r"[ \t]*(?:/\*(?:(?!\*/)[^\n])*\*/[ \t]*)*(?://[^\n]*)?(?=\r?\n|$)")


def _after_line_comment(text: str, pos: int) -> int:
    """``pos`` moved past trailing spaces, ``/* comments */`` and a ``// comment`` on the
    same line, if the rest of that line holds nothing else; else ``pos`` unchanged."""
    m = _LINE_REST.match(text, pos)
    if m is None:
        return pos
    end = m.end()
    return end - 1 if text.startswith("\r\n", end - 1) else end


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _child_indent(text: str, container: Node, siblings: Sequence[int]) -> str:
    if siblings:
        return _indent_at(text, siblings[0])
    return _indent_at(text, container.start) + _indent_unit(text)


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
    return [m.value for m in _find_members(node, path, top=top)]


def _find_members(node: Node, path: list[str], *, top: bool) -> list[Member]:
    """Every member below ``node`` that sets ``path``."""
    out: list[Member] = []
    for m in node.members:
        if m.key == path[0]:
            if len(path) == 1:
                out.append(m)
            elif m.value.kind == "object":
                out.extend(_find_members(m.value, path[1:], top=False))
        elif top and "." in m.key:
            parts = m.key.split(".")
            if parts == path[: len(parts)]:
                rest = path[len(parts) :]
                if not rest:
                    out.append(m)
                elif m.value.kind == "object":
                    out.extend(_find_members(m.value, rest, top=False))
    return out


def _container(root: Node, within: Sequence[str]) -> Node | None:
    """The object at the nested key path ``within`` (the last member of each name, as the
    parsers use the last); None when a key is missing. Raises
    :class:`~untitled3000.core.jsonc.JsoncError` when a value on the way is not an object."""
    node = root
    for key in within:
        found = [m.value for m in node.members if m.key == key]
        if not found:
            return None
        node = found[-1]
        if node.kind != "object":
            raise jsonc.JsoncError(f'"{".".join(within)}" must be an object', 1, 1)
    return node


def _base(text: str, within: Sequence[str], *, create: bool) -> tuple[str, Node | None]:
    """``text`` (an empty one becomes ``{}`` when ``create``) and the object at ``within``
    in it — created when missing and ``create``, else None."""
    root = parse(text)
    if root is None:
        if not create:
            return text, None
        text = _empty_root(text, "{}")
        root = parse(text)
        assert root is not None
    if root.kind != "object":
        raise jsonc.JsoncError("the file must contain an object", 1, 1)
    if not within:
        return text, root
    node = _container(root, within)
    if node is None and create:
        text = set_member(text, list(within), {})
        root = parse(text)
        assert root is not None
        node = _container(root, within)
    return text, node


def _empty_root(text: str, brackets: str) -> str:
    nl = _newline(text)
    base = text if not text or text.endswith("\n") else text + nl
    return base + brackets[0] + nl + brackets[1] + nl


PRETTY_WIDTH = 72  # with ``pretty``: a value longer than this on one line gets several


def _source(value: Any, pretty: bool) -> str:
    """``value`` as JSON source: one line, or — ``pretty`` and a non-empty object / list
    longer than :data:`PRETTY_WIDTH` on one line — two spaces per level (``\\n`` between
    the lines, relative to the line the value starts on)."""
    inline = dumps_inline(value)
    if not pretty or len(inline) <= PRETTY_WIDTH or not isinstance(value, dict | list) or not value:
        return inline
    return json.dumps(value, ensure_ascii=False, indent=2)


def _indent_unit(text: str) -> str:
    """The file's indentation step: the leading white space of its first indented line (a
    tab, or that many spaces); two spaces when nothing is indented."""
    m = re.search(r"^([ \t]+)\S", text, re.M)
    if m is None:
        return "  "
    lead = m.group(1)
    return "\t" if lead.startswith("\t") else lead


def _nested_entry(path: list[str], value: Any, note: str | None, *, pretty: bool = False) -> _Entry:
    """``"a": {\\n  "b": value, // note\\n}`` for path ``[a, b]`` (one line for one key)."""
    source = _source(value, pretty)
    if len(path) == 1:
        return _Entry(f"{dumps_inline(path[0])}: {source}", note)
    lines = [f"{'  ' * i}{dumps_inline(k)}: {{" for i, k in enumerate(path[:-1])]
    pad = "  " * (len(path) - 1)
    inner = f"{pad}{dumps_inline(path[-1])}: {source.replace(chr(10), chr(10) + pad)},"
    lines.append(inner + (f" // {note}" if note else ""))
    lines += [f"{'  ' * i}}}" + ("," if i else "") for i in range(len(path) - 2, -1, -1)]
    return _Entry("\n".join(lines))


def set_member(
    text: str,
    path: Sequence[str],
    value: Any,
    *,
    note: str | None = None,
    within: Sequence[str] = (),
    pretty: bool = False,
) -> str:
    """``text`` with the setting at ``path`` set to ``value``.

    Existing occurrences are replaced (all of them, so a nested and a dotted spelling never
    disagree); otherwise the member is added to the deepest existing object along the path,
    with ``note`` as a trailing ``//`` comment. An empty text becomes ``{ … }``.
    ``within``: ``path`` is looked up in the object there (see the module doc). ``pretty``:
    a long object / list value is written over several lines in the file's indentation
    (else on one line).
    """
    path = list(path)
    if not path:
        raise ValueError("empty path")
    text, root = _base(text, within, create=True)
    assert root is not None
    hits = _find(root, path, top=True)
    if hits:
        source = _reindent(_source(value, pretty), _indent_unit(text))
        nl = _newline(text)
        for node in sorted(hits, key=lambda n: n.start, reverse=True):
            lead = _indent_at(text, node.start)  # the indentation of the member's line
            text = text[: node.start] + source.replace("\n", nl + lead) + text[node.end :]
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
    entry = _nested_entry(path[depth:], value, note, pretty=pretty)
    if pretty:
        entry = _Entry(_reindent(entry.body, _indent_unit(text)), entry.note)
    return _insert_entries(text, node, siblings, [entry])


def remove_member(text: str, path: Sequence[str], *, within: Sequence[str] = ()) -> str:
    """``text`` without the members that set ``path`` (nested keys; dotted keys at the top
    level, or in the object at ``within``). Each goes with its comma and a trailing comment
    on its line; a member that has its lines to itself takes them along. Objects left empty
    stay. A text without such a member (or without the object at ``within``) comes back
    unchanged. Raises :class:`~untitled3000.core.jsonc.JsoncError` when the text is not
    valid JSONC or not an object."""
    path = list(path)
    if not path:
        raise ValueError("empty path")
    text, root = _base(text, within, create=False)
    if root is None:
        return text
    for m in sorted(_find_members(root, path, top=True), key=lambda m: m.key_start, reverse=True):
        start = m.key_start
        end = _after_line_comment(text, m.comma + 1 if m.comma is not None else m.value.end)
        line_start = _line_start(text, start)
        if not text[line_start:start].strip() and text.startswith(("\n", "\r\n"), end):
            start = line_start  # alone on its lines: they go
            end += 2 if text.startswith("\r\n", end) else 1
        else:
            while end < len(text) and text[end] in " \t":
                end += 1
        text = text[:start] + text[end:]
    return text


def member_at(text: str, key: str) -> int | None:
    """Offset of the top-level member ``key`` (its quoted name; the last one when it appears
    twice, as the parsers use the last), ``None`` without one. Raises
    :class:`~untitled3000.core.jsonc.JsoncError` when the text is not valid JSONC or not an
    object."""
    root = parse(text)
    if root is None:
        return None
    if root.kind != "object":
        raise jsonc.JsoncError("the file must contain an object", 1, 1)
    found = [m.key_start for m in root.members if m.key == key]
    return found[-1] if found else None


def _reindent(source: str, unit: str) -> str:
    """Two leading spaces per level in ``source``'s lines → ``unit`` per level."""
    if unit == "  ":
        return source
    out = []
    for line in source.split("\n"):
        stripped = line.lstrip(" ")
        out.append(unit * ((len(line) - len(stripped)) // 2) + stripped)
    return "\n".join(out)


def _commented_out(text: str, root: Node, name: str) -> tuple[int, int] | None:
    """(start, end) of a whole-line ``// "name": …`` comment directly in ``root`` (the
    commented-out example of a member), without its line break; ``None`` without one."""
    line = re.compile(r"^[ \t]*//[ \t]*" + re.escape(name) + r"[ \t]*:[^\r\n]*", re.M)
    for m in line.finditer(text, root.start, root.end):
        at = m.start()
        inside = any(mm.key_start <= at < mm.value.end for mm in root.members)
        # between a value and its comma (a comma on a later line): no place for a member
        before_comma = any(
            mm.value.end <= at and mm.comma is not None and mm.comma > at for mm in root.members
        )
        if not inside and not before_comma:
            return m.start(), m.end()
    return None


def add_member(text: str, key: str, source: str) -> tuple[str, int]:
    """``text`` (an object) with ``"key": source`` added to the top-level object, and the
    offset of the new member's name.

    The member takes the place of a whole-line ``// "key": …`` comment in the object (the
    commented-out example a template leaves), else it goes at the end. ``source`` is JSONC
    (comments allowed); ``\\n`` starts a new line at the member's indentation, and two
    leading spaces per level become the file's indentation step. The caller checks that
    ``key`` is not there yet (:func:`member_at`). An empty text becomes ``{ … }``. Raises
    :class:`~untitled3000.core.jsonc.JsoncError` like :func:`member_at`.
    """
    root = parse(text)
    if root is None:
        text = _empty_root(text, "{}")
        root = parse(text)
        assert root is not None
    if root.kind != "object":
        raise jsonc.JsoncError("the file must contain an object", 1, 1)
    siblings = [(m.key_start, m.value.end, m.comma) for m in root.members]
    name = dumps_inline(key)
    example = _commented_out(text, root, name)
    if example is not None:
        line = text[example[0] : example[1]]
        indent = line[: len(line) - len(line.lstrip(" \t"))]
    else:
        indent = _child_indent(text, root, [s[0] for s in siblings])
    parent = _indent_at(text, root.start)
    step = indent[len(parent) :] if indent.startswith(parent) and len(indent) > len(parent) else ""
    body = f"{name}: {_reindent(source, step or '  ')}"
    if example is not None:
        start, end = example
        before = [m for m in root.members if m.value.end <= start]
        after = any(m.key_start >= end for m in root.members)
        comma = after or (before[-1].comma is not None if before else True)
        nl = _newline(text)
        member = indent + _render(_Entry(body), comma=comma, nl=nl, indent=indent)
        out = text[:start] + member + text[end:]
        at = start + len(indent)
        if before and before[-1].comma is None:  # the member before it needs a comma now
            out = out[: before[-1].value.end] + "," + out[before[-1].value.end :]
            at += 1
        return out, at
    out = _insert_entries(text, root, siblings, [_Entry(body)])
    # the new line (a commented-out "key" further down does not start a line like this)
    head = _newline(text) + indent + name + ":"
    at = out.find(head, siblings[-1][1] if siblings else root.start)
    return out, (at + len(head) - len(name) - 1) if at >= 0 else 0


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
