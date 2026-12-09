"""Symfony translations: where a message key is defined.

``{{ 'module.invites.dates'|trans }}``, ``$translator->trans('module.invites.dates')``,
``t('…')``, ``new TranslatableMessage('…')`` — and any other string that is a key of a
translation file (a form ``'label' => 'user.name'``) — open the key in the project's
translation files: every folder named ``translations`` (the default ``translations/``,
bundles' ``Resources/translations``), files ``<domain>.<locale>.<ext>``:

* YAML — nested keys (``module:`` / ``invites:`` / ``dates:``), flat dotted keys
  (``module.invites.dates:``) and any mix of the two (``module.invites:`` / ``dates:``);
* XLIFF 1.2 / 2.0 — ``<trans-unit resname="…">`` / ``id``, ``<unit name="…">``,
  ``<source>…</source>``;
* PHP (``return ['module' => ['invites' => […]]]``) and JSON — nested or flat.

One location per file that has the key (one per locale and domain): several → the editor
shows a list titled ``messages.pl — the text``. A domain given in the call
(``|trans({}, 'admin')``, ``trans('k', [], 'admin')``, ``{% trans_default_domain %}``)
puts that domain's files first.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable

from untitled3000.core.definitions.common import Location, ProjectIndex, location

EXTS = (".yaml", ".yml", ".xlf", ".xliff", ".php", ".json")
TITLE_MAX = 60
_KEY_LIKE = re.compile(r"[\w\-]+(?:\.[\w\-]+)+")

#: ``(offset of the key in the file, end, the text when it is on the same line)``
type Keys = dict[str, tuple[int, int, str]]


def looks_like_key(value: str) -> bool:
    """A dotted identifier (``user.form.name``): worth a look in the translation files
    even without ``trans`` next to it."""
    return _KEY_LIKE.fullmatch(value) is not None


# -- YAML -----------------------------------------------------------------------------------------
_YAML_KEY = re.compile(
    r"""^(?P<indent>[ ]*)
        (?: (?P<q>['"])(?P<qk>(?:(?!(?P=q)).)*)(?P=q)      # a quoted key
          | (?P<k>[^\s'"\#\-:&*!|>{\[][^:\#]*?) )          # a plain one (no list item, anchor …)
        [ \t]*:(?:[ \t]+(?P<v>.*))?$""",
    re.X,
)


def yaml_keys(text: str) -> Keys:
    """Every key path of a YAML mapping, parents joined with ``.``."""
    out: Keys = {}
    stack: list[tuple[int, str]] = []  # (indent, key path so far)
    block_indent: int | None = None  # inside a ``|`` / ``>`` block scalar deeper than this
    pos = 0
    for raw in text.split("\n"):
        line = raw.rstrip("\r")
        start = pos
        pos += len(raw) + 1
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if block_indent is not None:
            if indent > block_indent:
                continue
            block_indent = None
        m = _YAML_KEY.match(line)
        if m is None:
            continue
        key = m.group("qk") if m.group("q") else m.group("k").strip()
        while stack and stack[-1][0] >= indent:
            stack.pop()
        path = f"{stack[-1][1]}.{key}" if stack else key
        value = (m.group("v") or "").strip()
        if value[:1] in ("|", ">"):
            block_indent = indent
            value = ""
        if not value or value.startswith("#"):
            stack.append((indent, path))
            value = ""
        g = "qk" if m.group("q") else "k"
        a = start + m.start(g)
        out.setdefault(path, (a, a + len(key), value.strip("'\"")))
    return out


# -- PHP arrays, JSON -----------------------------------------------------------------------------
_NESTED_TOKEN = re.compile(
    r"""(?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
      | (?P<open>\[|\{|\barray\s*\()
      | (?P<close>\]|\}|\))
      | (?P<paren>\()
      | (?P<arrow>=>|:)
      | (?P<comment>/\*.*?\*/|//[^\n]*|\#[^\n]*)
    """,
    re.S | re.X,
)


def nested_keys(text: str) -> Keys:
    """Key paths of nested PHP arrays (``'a' => ['b' => 'x']``) or JSON objects."""
    out: Keys = {}
    stack: list[str | None] = []  # the key each open bracket belongs to (None: not a key's)
    pending: tuple[str, int, int] | None = None  # a string that may turn out to be a key
    key: tuple[str, int, int] | None = None  # the key whose value comes next

    def path_of(name: str) -> str:
        return ".".join([s for s in stack if s] + [name])

    for m in _NESTED_TOKEN.finditer(text):
        kind = m.lastgroup
        if kind == "comment":
            continue
        if kind == "str":
            raw = m.group()[1:-1]
            if key is not None:  # a string value: 'key' => 'text'
                p = path_of(key[0])
                out.setdefault(p, (key[1], key[2], raw))
                key = None
            pending = (raw, m.start() + 1, m.end() - 1)
        elif kind == "arrow":
            key, pending = pending, None
        elif kind == "open":
            if key is not None:
                out.setdefault(path_of(key[0]), (key[1], key[2], ""))
                stack.append(key[0])
            else:
                stack.append(None)
            key = pending = None
        elif kind == "paren":
            stack.append(None)  # a call's parentheses close with ``)`` too
            key = pending = None
        else:  # close
            if stack:
                stack.pop()
            key = pending = None
    return out


# -- XLIFF ----------------------------------------------------------------------------------------
_XLIFF_UNIT = re.compile(
    r"""<(?:trans-unit|unit)\b(?P<attrs>[^>]*)>(?P<body>.*?)</(?:trans-unit|unit)>""", re.S
)
_XLIFF_ATTR = re.compile(r"""\b(resname|name|id)\s*=\s*(['"])(.*?)\2""")
_XLIFF_SOURCE = re.compile(r"<source\b[^>]*>(.*?)</source>", re.S)
_XLIFF_TARGET = re.compile(r"<target\b[^>]*>(.*?)</target>", re.S)


def _unxml(s: str) -> str:
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&")):
        s = s.replace(a, b)
    return s


def xliff_keys(text: str) -> Keys:
    out: Keys = {}
    for m in _XLIFF_UNIT.finditer(text):
        target = _XLIFF_TARGET.search(m.group("body"))
        value = " ".join(_unxml(target.group(1)).split()) if target else ""
        names: list[tuple[str, int, int]] = []
        attrs = {a.group(1): a for a in _XLIFF_ATTR.finditer(m.group("attrs"))}
        for attr in ("resname", "name", "id"):  # the key: resname / name, else the id
            a = attrs.get(attr)
            if a is not None:
                at = m.start("attrs") + a.start(3)
                names.append((_unxml(a.group(3)), at, at + len(a.group(3))))
        src = _XLIFF_SOURCE.search(m.group("body"))
        if src is not None:
            at = m.start("body") + src.start(1)
            names.append((_unxml(src.group(1)).strip(), at, at + len(src.group(1))))
        for name, a, b in names:
            out.setdefault(name, (a, b, value))
    return out


# -- files ----------------------------------------------------------------------------------------
def _parser(path: str) -> Callable[[str], Keys]:
    low = path.lower()
    if low.endswith((".yaml", ".yml")):
        return yaml_keys
    if low.endswith((".xlf", ".xliff")):
        return xliff_keys
    return nested_keys


def translation_files(index: ProjectIndex) -> list[str]:
    """Files in a folder named ``translations`` (anywhere in the project, not ``vendor``)."""
    out = []
    for f in index.files(EXTS):
        parts = f.replace("\\", "/").split("/")
        if "translations" in parts[:-1] or "Translations" in parts[:-1]:
            out.append(f)
    return out


def _domain_locale(path: str) -> tuple[str, str]:
    """``messages+intl-icu.pl.yaml`` → ("messages", "pl")."""
    parts = os.path.basename(path).split(".")
    if len(parts) >= 3:
        return ".".join(parts[:-2]).split("+")[0], parts[-2]
    return parts[0], ""


def key_definitions(index: ProjectIndex, key: str, domain: str | None = None) -> list[Location]:
    """Where the message ``key`` is defined: one location per translation file that has it
    (the files of ``domain`` first, then by domain and locale)."""
    key = key.strip()
    if not key:
        return []
    last = key.rsplit(".", 1)[-1]
    found: list[tuple[tuple[int, str, str], Location]] = []
    for f in translation_files(index):
        text = index.read(f)
        if text is None or last not in text:
            continue
        keys = index.memo("translation-keys", f, _parser(f)) or {}
        hit = keys.get(key)
        if hit is None:
            continue
        a, b, value = hit
        dom, locale = _domain_locale(f)
        label = f"{dom}.{locale}" if locale else dom
        if value:
            shown = value if len(value) <= TITLE_MAX else value[: TITLE_MAX - 1] + "…"
            label = f"{label} — {shown}"
        order = (0 if domain and dom == domain else 1, dom, locale)
        found.append((order, location(f, text, a, b, label)))
    found.sort(key=lambda item: item[0])
    return [loc for _, loc in found]


# -- the call around a string ---------------------------------------------------------------------
_TWIG_TRANS_AFTER = re.compile(r"""\s*\|\s*trans\b(?:\s*\(\s*(?P<args>[^)]*)\))?""")
_TRANS_CALL_BEFORE = re.compile(
    r"(?:->\s*trans|\bt|\btrans|\bTranslatableMessage|\b__|\b_)\s*\(\s*$"
)
_DEFAULT_DOMAIN = re.compile(r"""\{%-?\s*trans_default_domain\s+(['"])([^'"]+)\1""")
_STRING = re.compile(r"""(['"])((?:(?!\1)[^\\\n]|\\.)*)\1""")


def is_trans_call(before: str) -> bool:
    """``before`` (the text up to a string's opening quote) ends in ``->trans(``, ``t(``,
    ``new TranslatableMessage(``."""
    return _TRANS_CALL_BEFORE.search(before) is not None


def twig_domain(text: str, after: str) -> str | None:
    """The domain of ``'key'|trans({…}, 'domain')`` (``after``: the text following the
    string's closing quote), else the template's ``{% trans_default_domain %}``."""
    m = _TWIG_TRANS_AFTER.match(after)
    if m is not None and m.group("args"):
        args = re.sub(r"\{[^{}]*\}", "{}", m.group("args"))  # the parameters map
        parts = [p.strip() for p in args.split(",")]
        if len(parts) >= 2:
            s = _STRING.fullmatch(parts[1])
            if s is not None:
                return s.group(2)
    d = _DEFAULT_DOMAIN.search(text)
    return d.group(2) if d is not None else None


def is_twig_trans(after: str) -> bool:
    return _TWIG_TRANS_AFTER.match(after) is not None


def php_domain(after: str) -> str | None:
    """The third argument of ``trans('key', [...], 'domain')`` (``after``: the text
    following the key's closing quote)."""
    m = re.match(r"""\s*,\s*(?:\[[^\]]*\]|array\([^)]*\)|\$\w+)\s*,\s*(['"])([^'"]+)\1""", after)
    return m.group(2) if m is not None else None
