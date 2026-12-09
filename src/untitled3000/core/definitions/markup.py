"""HTML (also the markup of Twig and PHP files): what an attribute value points at.

* ``class="btn btn-primary"`` (also ``:class``, ``className``, ``class:list``) → the CSS
  rule of that class (``styles.py``), ``id="main"`` → ``#main``;
* ``onclick="save()"`` and any other ``on…`` attribute, code in ``<script>`` → the
  JavaScript function (``scripts.py``);
* Stimulus: ``data-controller="hello"`` → ``assets/controllers/hello_controller.js``,
  ``data-action="click->hello#greet"`` → the controller or its ``greet()`` method,
  ``data-hello-target="name"`` → the controller's ``static targets``;
* ``<link href="…">`` / ``<script src="…">`` / ``<img src="…">`` with a relative path →
  the file.
"""

from __future__ import annotations

import os
import re

from untitled3000.core.definitions import scripts, styles
from untitled3000.core.definitions.common import Location, ProjectIndex, location, token_at

_ATTR = re.compile(r"""([\w:@.\-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.S)


def attribute_at(text: str, offset: int) -> tuple[str, int, int] | None:
    """``(attribute name, value start, value end)`` of the attribute value containing
    ``offset`` inside an HTML tag."""
    lt = text.rfind("<", 0, offset)
    if lt < 0:
        return None
    gt = text.rfind(">", lt, offset)
    # a ``>`` inside a Twig expression or an attribute value does not close the tag
    if gt >= 0 and not _inside_quotes(text, lt, gt):
        return None
    end = text.find(">", offset)
    while end >= 0 and _inside_quotes(text, lt, end):
        end = text.find(">", end + 1)
    if end < 0:
        end = len(text)
    for m in _ATTR.finditer(text, lt, end):
        g = 2 if m.group(2) is not None else 3
        if m.start(g) <= offset <= m.end(g):
            return m.group(1).lower(), m.start(g), m.end(g)
    return None


def _inside_quotes(text: str, a: int, i: int) -> bool:
    quote = ""
    for ch in text[a:i]:
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
    return quote != ""


def in_script(text: str, offset: int) -> bool:
    open_at = text.lower().rfind("<script", 0, offset)
    if open_at < 0:
        return False
    close = text.lower().rfind("</script", open_at, offset)
    gt = text.find(">", open_at)
    return close < 0 and 0 <= gt < offset


def in_style(text: str, offset: int) -> bool:
    open_at = text.lower().rfind("<style", 0, offset)
    if open_at < 0:
        return False
    close = text.lower().rfind("</style", open_at, offset)
    gt = text.find(">", open_at)
    return close < 0 and 0 <= gt < offset


# -- Stimulus -------------------------------------------------------------------------------------
def stimulus_files(index: ProjectIndex, name: str) -> list[str]:
    """``hello`` → ``assets/controllers/hello_controller.js``; ``users--list`` →
    ``users/list_controller.js``; ``my-widget`` → ``my_widget_controller.js`` (or with
    ``-``); ``.ts`` too."""
    if index.root is None or not name:
        return []
    parts = name.split("--")
    stem = parts[-1]
    folders = parts[:-1]
    out = []
    for base in ("assets/controllers", "assets/js/controllers", "assets/scripts/controllers"):
        for s in {stem.replace("-", "_"), stem}:
            for ext in (".js", ".ts", ".mjs", ".jsx", ".tsx"):
                p = os.path.join(index.root, *base.split("/"), *folders, f"{s}_controller{ext}")
                if os.path.isfile(p):
                    out.append(os.path.normpath(p))
    if not out:  # a UX package's controller (symfony--ux-…) or another layout
        want = (stem.replace("-", "_") + "_controller.").lower()
        alt = (stem + "_controller.").lower()
        for f in index.files((".js", ".ts")):
            base = os.path.basename(f).lower()
            if base.startswith((want, alt)):
                out.append(f)
    return out


def stimulus_controller(index: ProjectIndex, name: str) -> list[Location]:
    return [
        Location(f, 0, 0, None, f"Stimulus controller {name}") for f in stimulus_files(index, name)
    ]


def stimulus_method(index: ProjectIndex, controller: str, method: str) -> list[Location]:
    out = []
    pattern = re.compile(r"^[ \t]*(?:async\s+)?(" + re.escape(method) + r")\s*\([^)]*\)\s*\{", re.M)
    for f in stimulus_files(index, controller):
        text = index.read(f) or ""
        for m in pattern.finditer(text):
            out.append(location(f, text, m.start(1), m.end(1), f"{controller}#{method}"))
    return out or stimulus_controller(index, controller)


def stimulus_target(index: ProjectIndex, controller: str, target: str) -> list[Location]:
    out = []
    for f in stimulus_files(index, controller):
        text = index.read(f) or ""
        m = re.search(r"static\s+targets\s*=\s*\[([^\]]*)\]", text)
        if m is not None:
            t = re.search(r"(['\"])(" + re.escape(target) + r")\1", m.group(1))
            if t is not None:
                at = m.start(1) + t.start(2)
                out.append(location(f, text, at, at + len(target), f"target {target}"))
                continue
        out.append(Location(f, 0, 0, None, f"Stimulus controller {controller}"))
    return out


def _stimulus_action(index: ProjectIndex, value: str, rel: int) -> list[Location]:
    """``click->hello#greet:prevent`` with the caret at ``rel`` within the value."""
    for m in re.finditer(r"(?:[\w.:\-@]+->)?([\w\-]+)#([\w]+)", value):
        if m.start() <= rel <= m.end():
            if rel <= m.end(1):
                return stimulus_controller(index, m.group(1))
            return stimulus_method(index, m.group(1), m.group(2))
    return []


# -- the entry point ------------------------------------------------------------------------------
_CLASS_CHARS = r"\w\-:/@.\[\]%!"


def definitions(
    index: ProjectIndex, path: str, text: str, offset: int, syntax: str
) -> list[Location]:
    if in_style(text, offset):
        return styles.definitions(index, path, text, offset, "css")
    if in_script(text, offset):
        return scripts.definitions(index, path, text, offset, "javascript")
    attr = attribute_at(text, offset)
    if attr is None:
        return []
    name, va, vb = attr
    value = text[va:vb]
    rel = offset - va
    if name in (
        "class",
        ":class",
        "classname",
        "class:list",
        "v-bind:class",
        "ngclass",
        "[ngclass]",
    ):
        tok = token_at(value, rel, _CLASS_CHARS)
        if tok is None:
            return []
        cls = value[tok[0] : tok[1]].strip(".:")
        if not cls or "{" in cls or "}" in cls:
            return []
        return styles.class_definitions(index, path, text, cls)
    if name == "id":
        tok = token_at(value, rel, r"\w\-")
        return styles.id_definitions(index, path, text, value[tok[0] : tok[1]]) if tok else []
    if (name.startswith("on") and len(name) > 2) or name.startswith(("@", "v-on:", "x-on:")):
        tok = token_at(value, rel, r"\w$")
        if tok is None:
            return []
        return scripts.function_definitions(index, path, text, value[tok[0] : tok[1]])
    if name == "data-controller":
        tok = token_at(value, rel, r"\w\-")
        return stimulus_controller(index, value[tok[0] : tok[1]]) if tok else []
    if name == "data-action":
        return _stimulus_action(index, value, rel)
    m = re.fullmatch(r"data-([\w\-]+)-target", name)
    if m is not None:
        tok = token_at(value, rel, r"\w")
        return stimulus_target(index, m.group(1), value[tok[0] : tok[1]]) if tok else []
    if name in ("href", "src", "action", "data-src") and value and "{" not in value:
        return _file_reference(index, path, value)
    return []


def _file_reference(index: ProjectIndex, path: str, value: str) -> list[Location]:
    if re.match(r"^[a-z][\w+.-]*:|^#|^//", value):
        return []
    clean = value.split("?", 1)[0].split("#", 1)[0]
    bases = [os.path.dirname(path)] if path else []
    if index.root is not None:
        bases += [os.path.join(index.root, "public"), index.root]
    for base in bases:
        p = os.path.normpath(
            os.path.join(base, clean.lstrip("/") if clean.startswith("/") else clean)
        )
        if os.path.isfile(p):
            return [Location(p, 0, 0, None, value)]
    return []
