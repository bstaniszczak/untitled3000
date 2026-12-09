"""Symfony routes: where a route name is defined, read from the files (no ``bin/console``).

* PHP attributes ``#[Route('/blog/{id}', name: 'blog_show')]`` (also the positional name,
  ``#[Route('/x', 'name')]``) and the old annotations ``@Route("/x", name="x")``; a
  ``#[Route]`` on the class adds its ``name`` as a prefix to the methods' names;
* YAML ``config/routes.yaml``, ``config/routes/**/*.yaml`` — top-level keys, also inside
  ``when@dev:``;
* XML ``<route id="name" …>`` and PHP configurators ``->add('name', …)`` in
  ``config/routes``.

:func:`route_definitions` answers ``[Location]`` for a name; :func:`route_call_before`
says whether a string is the route argument of ``path()`` / ``url()`` /
``redirectToRoute()`` / ``generateUrl()`` / ``->generate()``.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

from untitled3000.core.definitions.common import Location, ProjectIndex, args_end, location

_ROUTE_CALL = re.compile(
    r"(?:\b(?:path|url|generateUrl|redirectToRoute|generate|is_route|absolute_url)|->\s*generate)"
    r"\s*\(\s*$"
)


def route_call_before(before: str) -> bool:
    """``before`` (the text up to a string's opening quote) ends in a route call."""
    return _ROUTE_CALL.search(before) is not None


@dataclass(frozen=True, slots=True)
class _Route:
    name: str
    start: int  # offset of the name in the file (or of the definition)
    end: int
    detail: str


_ATTR = re.compile(r"#\[\s*(?:[\w\\]*\\)?Route\s*\(|@(?:[\w\\]*\\)?Route\s*\(")
_CLASS = re.compile(r"^\s*(?:(?:abstract|final|readonly)\s+)*class\s+\w+", re.M)
_NAME_ARG = re.compile(r"""\bname\s*[:=]\s*(['"])([^'"\n]+)\1""")
_POSITIONAL = re.compile(r"""^\s*(['"])[^'"\n]*\1\s*,\s*(['"])([^'"\n]+)\2""")
_PATH_ARG = re.compile(r"""^\s*(?:path\s*[:=]\s*)?(['"])([^'"\n]*)\1""")


def _attribute_name(text: str, a: int, b: int) -> tuple[str, int, int] | None:
    args = text[a:b]
    m = _NAME_ARG.search(args)
    if m is not None:
        return m.group(2), a + m.start(2), a + m.end(2)
    m = _POSITIONAL.match(args)
    if m is not None:
        return m.group(3), a + m.start(3), a + m.end(3)
    return None


def php_routes(text: str) -> list[_Route]:
    """The named routes of a controller file (class prefix applied)."""
    if "Route" not in text:
        return []
    cls = _CLASS.search(text)
    class_at = cls.start() if cls is not None else -1
    prefix = ""
    out: list[_Route] = []
    for m in _ATTR.finditer(text):
        a = m.end()
        b = args_end(text, a)
        named = _attribute_name(text, a, b)
        path = _PATH_ARG.match(text[a:b])
        detail = path.group(2) if path is not None else ""
        if class_at >= 0 and m.start() < class_at:
            prefix = named[0] if named else ""
            continue
        if named is None:
            # no name: Symfony derives one from the class and the method
            default = _default_name(text, cls, b)
            if default:
                out.append(_Route(prefix + default, m.start(), m.end() - 1, detail))
            continue
        out.append(_Route(prefix + named[0], named[1], named[2], detail))
    return out


_NS = re.compile(r"^\s*namespace\s+([\w\\]+)\s*[;{]", re.M)
_METHOD = re.compile(r"\bfunction\s+(\w+)\s*\(")


def _default_name(text: str, cls: re.Match[str] | None, after: int) -> str:
    """The name Symfony gives a route without one (``AttributeRouteControllerLoader``):
    ``App\\Controller\\BlogController::show`` → ``app_blog_show``."""
    method = _METHOD.search(text, after)
    if cls is None or method is None or method.group(1) == "__invoke":
        return ""
    ns = _NS.search(text)
    short = cls.group(0).split()[-1]
    fqcn = f"{ns.group(1)}\\{short}" if ns else short
    name = (fqcn.replace("\\", "_") + "_" + method.group(1)).lower()
    name = re.sub(r"(bundle|controller)_", "_", name)
    if method.group(1).endswith(("Action", "_action")):
        name = re.sub(r"action(_\d+)?$", r"\1", name)
    return name.replace("__", "_")


_YAML_KEY = re.compile(
    r"""^(?P<indent>[ \t]*)(?P<q>['"]?)(?P<name>[\w.:\-/@]+)(?P=q)[ \t]*:(?:[ \t]|$)"""
)


def yaml_routes(text: str) -> list[_Route]:
    out: list[_Route] = []
    pos = 0
    when_indent: int | None = None
    for raw in text.split("\n"):
        line = raw.rstrip("\r")
        start = pos
        pos += len(raw) + 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _YAML_KEY.match(line)
        indent = len(line) - len(line.lstrip(" \t"))
        if indent == 0:
            when_indent = None
        if m is None:
            continue
        name = m.group("name")
        if indent == 0:
            if name.startswith("when@"):
                when_indent = -1  # the next deeper key fixes it
                continue
            out.append(_Route(name, start + m.start("name"), start + m.end("name"), ""))
        elif when_indent is not None:
            if when_indent == -1:
                when_indent = indent
            if indent == when_indent:
                out.append(_Route(name, start + m.start("name"), start + m.end("name"), ""))
    return out


_XML_ROUTE = re.compile(r"""<route\b[^>]*?\bid\s*=\s*(['"])([^'"]+)\1""")
_PHP_CONF = re.compile(r"""->\s*add\s*\(\s*(['"])([^'"]+)\1""")


def config_routes(text: str, ext: str) -> list[_Route]:
    if ext in (".yaml", ".yml"):
        return yaml_routes(text)
    pattern = _XML_ROUTE if ext == ".xml" else _PHP_CONF
    return [_Route(m.group(2), m.start(2), m.end(2), "") for m in pattern.finditer(text)]


def _config_files(index: ProjectIndex) -> list[str]:
    if index.root is None:
        return []
    config = os.path.join(index.root, "config")
    out = []
    for f in index.files((".yaml", ".yml", ".xml", ".php")):
        rel = os.path.relpath(f, config).replace("\\", "/")
        if rel.startswith("../"):
            continue
        if rel.startswith("routes") or "/routes" in rel or rel.startswith("routing"):
            out.append(f)
    return out


def _controller_files(index: ProjectIndex) -> list[str]:
    if index.root is None:
        return []
    out = []
    for f in index.files((".php",)):
        rel = os.path.relpath(f, index.root).replace("\\", "/")
        if rel.startswith(("config/", "public/", "tests/", "migrations/", "bin/")):
            continue
        out.append(f)
    return out


def route_definitions(index: ProjectIndex, name: str) -> list[Location]:
    """Every place the route ``name`` is defined (attributes first, then config files)."""
    found: list[Location] = []
    for f in _controller_files(index):
        text = index.read(f)
        if text is None or "Route" not in text:
            continue
        routes = index.memo("php-routes", f, php_routes) or []
        for r in routes:
            if r.name == name:
                title = f"route {name}" + (f" {r.detail}" if r.detail else "")
                found.append(location(f, text, r.start, r.end, title))
    for f in _config_files(index):
        text = index.read(f)
        if text is None or name not in text:
            continue
        ext = os.path.splitext(f)[1].lower()
        for r in config_routes(text, ext):
            if r.name == name:
                found.append(location(f, text, r.start, r.end, f"route {name}"))
    return found
