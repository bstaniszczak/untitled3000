"""Scope selectors (Sublime / TextMate) matched against a scope stack, with a score.

A scope stack is a space-separated list of scopes, outermost first:
``"source.python string.quoted.double.python"``. A selector element (``string.quoted``)
matches a scope when its dot-separated parts are a prefix of the scope's parts.

Supported selector syntax: descendant paths (``meta.mapping.key string``), alternatives
(``,`` and ``|``), exclusion (``a - b``), intersection (``a & b``) and parentheses.

The score orders matching rules like Sublime does: a selector whose last element matches a
*deeper* scope of the stack wins, then one matching *more parts* of that scope, then one
with more elements in its path. Equal scores: the later rule in the scheme wins (the
caller's job).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

Score = tuple[int, int, int]  # (depth of the deepest matched scope, parts matched, path length)

_TOKEN = re.compile(r"\s*(?:(?P<op>[(),|&])|(?P<minus>-)|(?P<name>[\w*][\w.\-+#*]*))")


class SelectorError(ValueError):
    pass


@dataclass(frozen=True)
class _Path:
    names: tuple[tuple[str, ...], ...]


@dataclass(frozen=True)
class _Op:
    op: str  # "or" | "minus" | "and"
    left: _Node
    right: _Node


_Node = _Path | _Op


def _tokens(src: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = 0
    src = src.rstrip()
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m or m.end() == pos:
            raise SelectorError(f"bad selector at {pos}: {src!r}")
        kind = m.lastgroup or ""
        out.append((kind, m.group(kind)))
        pos = m.end()
    return out


class _Parser:
    def __init__(self, src: str) -> None:
        self.toks = _tokens(src)
        self.i = 0

    def peek(self) -> tuple[str, str] | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def parse(self) -> _Node | None:
        if not self.toks:
            return None
        node = self.alt()
        if self.peek() is not None:
            raise SelectorError(f"unexpected {self.peek()}")
        return node

    def _is_sep(self) -> bool:
        t = self.peek()
        return t is not None and t[0] == "op" and t[1] in ",|"

    def alt(self) -> _Node:
        while self._is_sep():  # tolerate empty alternatives: "a, , b", "a || b", "a,"
            self.i += 1
        node = self.minus()
        while self._is_sep():
            while self._is_sep():
                self.i += 1
            if self.peek() in (None, ("op", ")")):
                break
            node = _Op("or", node, self.minus())
        return node

    def minus(self) -> _Node:
        node = self.unit()
        while (t := self.peek()) and (t[0] == "minus" or t == ("op", "&")):
            self.i += 1
            node = _Op("minus" if t[0] == "minus" else "and", node, self.unit())
        return node

    def unit(self) -> _Node:
        t = self.peek()
        if t == ("op", "("):
            self.i += 1
            node = self.alt()
            if self.peek() != ("op", ")"):
                raise SelectorError("')' expected")
            self.i += 1
            return node
        names: list[tuple[str, ...]] = []
        while (t := self.peek()) and t[0] == "name":
            names.append(tuple(p for p in t[1].split(".") if p))
            self.i += 1
        if not names:
            raise SelectorError(f"scope name expected, got {t}")
        return _Path(tuple(names))


@lru_cache(maxsize=4096)
def _compile(selector: str) -> _Node | None:
    return _Parser(selector).parse()


def _element_matches(name: tuple[str, ...], scope: tuple[str, ...]) -> bool:
    if len(name) > len(scope):
        return False
    return all(n == "*" or n == s for n, s in zip(name, scope, strict=False))


def _match_path(path: _Path, stack: list[tuple[str, ...]]) -> Score | None:
    names = path.names
    last = names[-1]
    for j in range(len(stack) - 1, -1, -1):
        if not _element_matches(last, stack[j]):
            continue
        # earlier names must match earlier scopes, in order (closest first)
        k = j - 1
        ok = True
        for name in reversed(names[:-1]):
            while k >= 0 and not _element_matches(name, stack[k]):
                k -= 1
            if k < 0:
                ok = False
                break
            k -= 1
        if ok:
            return (j + 1, len(last), len(names))
    return None


def _eval(node: _Node, stack: list[tuple[str, ...]]) -> Score | None:
    if isinstance(node, _Path):
        return _match_path(node, stack)
    left = _eval(node.left, stack)
    if node.op == "or":
        right = _eval(node.right, stack)
        if left is None:
            return right
        return left if right is None else max(left, right)
    if left is None:
        return None
    right = _eval(node.right, stack)
    if node.op == "minus":
        return None if right is not None else left
    return None if right is None else max(left, right)  # and


def score(selector: str, scope: str) -> Score | None:
    """Score of ``selector`` against the scope stack ``scope``; ``None`` = no match.

    Raises :class:`SelectorError` for a selector it cannot parse. An empty selector
    matches nothing.
    """
    node = _compile(selector)
    if node is None:
        return None
    stack = [tuple(s.split(".")) for s in scope.split()]
    return _eval(node, stack)
