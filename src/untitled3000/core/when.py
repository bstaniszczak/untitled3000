"""``when`` clauses for keybindings and commands (VS Code-like, small).

Grammar::

    expr    := or
    or      := and ("||" and)*
    and     := unary ("&&" unary)*
    unary   := "!" unary | cmp
    cmp     := atom (("==" | "!=") literal)?
    atom    := IDENT | literal | "(" expr ")"
    literal := 'str' | "str" | number | true | false

An identifier evaluates to the context value (missing → ``None`` → falsy). ``==`` / ``!=``
compare JSON-style: a bool equals only a bool (``flag == 1`` is false when ``flag`` is
``true``), a number equals a number of the same value (``2 == 2.0``), a string a string.
Parsed clauses are cached.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from functools import lru_cache
from typing import Any

Context = Mapping[str, Any]
Predicate = Callable[[Context], bool]

_TOKEN = re.compile(
    r"""\s*(?:
        (?P<op>&&|\|\||==|!=|!|\(|\))
      | (?P<str>'[^']*'|"[^"]*")
      | (?P<num>-?\d+(?:\.\d+)?)
      | (?P<ident>[A-Za-z_][A-Za-z0-9_.]*)
    )""",
    re.VERBOSE,
)


class WhenError(ValueError):
    pass


def _equal(a: Any, b: Any) -> bool:
    """JSON equality: unlike Python's, ``True`` is not ``1`` and ``False`` is not ``0``."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    return a == b


def _tokenize(src: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = 0
    src = src.rstrip()
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m or m.end() == pos:
            raise WhenError(f"bad token at {pos} in {src!r}")
        kind = m.lastgroup or ""
        out.append((kind, m.group(kind)))
        pos = m.end()
    return out


class _Parser:
    def __init__(self, src: str) -> None:
        self.src = src
        self.toks = _tokenize(src)
        self.i = 0

    def peek(self) -> tuple[str, str] | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self, value: str | None = None) -> tuple[str, str]:
        t = self.peek()
        if t is None or (value is not None and t[1] != value):
            raise WhenError(f"expected {value or 'token'} in {self.src!r}")
        self.i += 1
        return t

    def parse(self) -> Predicate:
        p = self.or_()
        if self.peek() is not None:
            raise WhenError(f"unexpected {self.peek()[1]!r} in {self.src!r}")  # type: ignore[index]
        return lambda ctx: bool(p(ctx))

    def or_(self) -> Callable[[Context], Any]:
        left = self.and_()
        while (t := self.peek()) and t[1] == "||":
            self.take()
            right = self.and_()
            left = (lambda a, b: lambda c: bool(a(c)) or bool(b(c)))(left, right)
        return left

    def and_(self) -> Callable[[Context], Any]:
        left = self.unary()
        while (t := self.peek()) and t[1] == "&&":
            self.take()
            right = self.unary()
            left = (lambda a, b: lambda c: bool(a(c)) and bool(b(c)))(left, right)
        return left

    def unary(self) -> Callable[[Context], Any]:
        t = self.peek()
        if t and t[1] == "!":
            self.take()
            inner = self.unary()
            return lambda c: not inner(c)
        return self.cmp()

    def cmp(self) -> Callable[[Context], Any]:
        left = self.atom()
        t = self.peek()
        if t and t[1] in ("==", "!="):
            op = self.take()[1]
            lit = self.literal()
            if op == "==":
                return lambda c: _equal(left(c), lit)
            return lambda c: not _equal(left(c), lit)
        return left

    def atom(self) -> Callable[[Context], Any]:
        t = self.peek()
        if t is None:
            raise WhenError(f"unexpected end of {self.src!r}")
        if t[1] == "(":
            self.take()
            inner = self.or_()
            self.take(")")
            return inner
        if t[0] == "ident" and t[1] not in ("true", "false"):
            self.take()
            name = t[1]
            return lambda c: c.get(name)
        value = self.literal()
        return lambda c: value

    def literal(self) -> Any:
        kind, text = self.take()
        if kind == "str":
            return text[1:-1]
        if kind == "num":
            return float(text) if "." in text else int(text)
        if kind == "ident" and text in ("true", "false"):
            return text == "true"
        raise WhenError(f"expected literal, got {text!r} in {self.src!r}")


@lru_cache(maxsize=1024)
def compile_when(src: str) -> Predicate:
    if not src.strip():
        return lambda ctx: True
    return _Parser(src).parse()


def evaluate(src: str | None, ctx: Context) -> bool:
    return True if not src else compile_when(src)(ctx)
