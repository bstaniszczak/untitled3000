"""Twig: go to the definition of what is under the caret in a template.

* a function ``{{ asset(…) }}``, a filter ``{{ x|trans }}``, a test ``is divisible by`` →
  the Twig extension that registers it: ``new TwigFunction('name', [$this, 'method'])``
  (the method when the callable names one, also ``[Runtime::class, 'm']`` and
  ``$this->m(...)``), ``#[AsTwigFunction('name')]`` / ``#[AsTwigFilter]`` /
  ``#[AsTwigTest]``; the project's ``src/`` first, then ``vendor/`` (Twig itself, the
  Symfony bridges and bundles);
* ``path('route')`` / ``url('route')`` → the route (``routes.py``);
* ``{% extends / include / embed / import / from / use %}``, ``include()``, ``source()``
  and any ``'….twig'`` string → the template (``templates/``, ``@Bundle/…``, the paths of
  ``config/packages/twig.yaml``);
* ``'user.form.name'|trans`` (``t('…')``, any string that is a message key) → the key in
  the translation files (``translations.py``);
* ``asset('images/logo.png')`` → the file in ``public/`` or ``assets/``;
  ``stimulus_controller('hello')`` → ``assets/controllers/hello_controller.js``;
* macros: ``forms.input()`` after ``{% import 'forms.html.twig' as forms %}``,
  ``{% from … import input %}``, ``_self.input()``;
* ``{% block name %}`` → the same block in the parent templates (``extends`` chain);
* outside Twig tags the markup rules apply (``markup.py``): CSS classes / ids,
  JavaScript functions, Stimulus controllers / actions.
"""

from __future__ import annotations

import os
import re

from untitled3000.core.definitions import markup, routes, translations
from untitled3000.core.definitions.common import Location, ProjectIndex, location, token_at

_TEMPLATE_CALL = re.compile(
    r"(?:\b(?:render|renderView|renderBlock|renderForm|include|source|Template|template_from_string)"
    r"\s*\(\s*(?:\[\s*)?"
    r"|\{%-?\s*(?:extends|include|embed|import|from|use|form_theme\s+\w+(?:\s+with)?)\s+(?:\[\s*)?"
    r"|\btemplate\s*[:=]\s*)$"
)
_ASSET_CALL = re.compile(r"\b(?:asset|absolute_url\s*\(\s*asset|importmap)\s*\(\s*$")
_STIMULUS_CALL = re.compile(r"\b(?:stimulus_controller|stimulus_target|stimulus_action)\s*\(\s*$")
_STIMULUS_ACTION_2ND = re.compile(r"\bstimulus_action\s*\(\s*(['\"])([\w\-/]+)\1\s*,\s*$")


def template_call_before(before: str) -> bool:
    return _TEMPLATE_CALL.search(before) is not None


# -- Twig tags ------------------------------------------------------------------------------------
def _twig_region(text: str, offset: int) -> tuple[int, int, str] | None:
    """The ``{{ … }}`` / ``{% … %}`` around ``offset``: (start, end, kind)."""
    a = max(text.rfind("{{", 0, offset + 1), text.rfind("{%", 0, offset + 1))
    if a < 0:
        return None
    kind = text[a : a + 2]
    close = "}}" if kind == "{{" else "%}"
    end = text.find(close, a + 2)
    if end < 0:
        end = len(text)
    # a tag closed before the caret: we are outside
    if end + 2 <= offset:
        return None
    return a, end, kind


def _string_in(text: str, a: int, b: int, offset: int) -> tuple[int, int] | None:
    i = a
    while i < b:
        ch = text[i]
        if ch in "'\"":
            j = i + 1
            while j < b and text[j] != ch:
                j += 2 if text[j] == "\\" else 1
            if i < offset <= j:
                return i + 1, min(j, b)
            i = j + 1
            continue
        i += 1
    return None


# -- templates ------------------------------------------------------------------------------------
def _twig_paths(index: ProjectIndex) -> list[tuple[str, str | None]]:
    """``(folder, namespace or None)`` from ``config/packages/twig.yaml``'s ``paths``."""
    if index.root is None:
        return []
    out: list[tuple[str, str | None]] = []
    cfg = os.path.join(index.root, "config", "packages", "twig.yaml")
    text = index.read(cfg) or ""
    in_paths = False
    for line in text.split("\n"):
        if re.match(r"\s+paths\s*:", line):
            in_paths = True
            continue
        if in_paths:
            m = re.match(r"""\s+['"]?([^'":]+)['"]?\s*:\s*['"]?([\w]*)['"]?\s*$""", line)
            if m is None:
                if line.strip() and not line.strip().startswith("#"):
                    in_paths = False
                continue
            folder = m.group(1).replace("%kernel.project_dir%", index.root)
            if not os.path.isabs(folder):
                folder = os.path.join(index.root, folder)
            ns = m.group(2) if m.group(2) not in ("", "~", "null") else None
            out.append((folder, ns))
    return out


def _bundle_dirs(index: ProjectIndex, ns: str) -> list[str]:
    """``vendor/*/*`` packages that may be the bundle ``@Ns`` (``WebProfiler`` →
    ``symfony/web-profiler-bundle``)."""
    if index.root is None:
        return []
    want = re.sub(r"[^a-z]", "", ns.lower())
    vendor = os.path.join(index.root, "vendor")
    out: list[str] = []
    try:
        owners = os.listdir(vendor)
    except OSError:
        return out
    for owner in owners:
        d = os.path.join(vendor, owner)
        try:
            packages = os.listdir(d)
        except OSError:
            continue
        for pkg in packages:
            flat = re.sub(r"[^a-z]", "", pkg.lower()).removesuffix("bundle")
            if flat and (flat == want or flat.endswith(want) or want.endswith(flat)):
                out.append(os.path.join(d, pkg))
    return out


def _project_bundle_dirs(index: ProjectIndex, ns: str) -> list[str]:
    """Folders of the project's own bundles named ``@Ns``: Symfony takes a bundle's
    templates from the folder of its class (``Modules/FooBundle/FooBundle.php`` →
    ``@Foo`` in ``Modules/FooBundle/Resources/views``), which needs not be in vendor/."""
    want = f"{ns}Bundle.php".lower()
    return [
        os.path.dirname(f) for f in index.files([".php"]) if os.path.basename(f).lower() == want
    ]


def template_files(index: ProjectIndex, name: str) -> list[str]:
    name = name.strip()
    if not name or index.root is None:
        return []
    candidates: list[str] = []
    root = index.root
    if name.startswith("@"):
        ns, _, rest = name[1:].partition("/")
        candidates.append(os.path.join(root, "templates", "bundles", f"{ns}Bundle", rest))
        if ns == "App":
            candidates.append(os.path.join(root, "templates", rest))
        for folder, fns in _twig_paths(index):
            if fns == ns:
                candidates.append(os.path.join(folder, rest))
        for d in _project_bundle_dirs(index, ns) + _bundle_dirs(index, ns):
            candidates += [
                os.path.join(d, "templates", rest),
                os.path.join(d, "Resources", "views", rest),
                os.path.join(d, "src", "Resources", "views", rest),
            ]
    else:
        candidates.append(os.path.join(root, "templates", name))
        for folder, fns in _twig_paths(index):
            if fns is None:
                candidates.append(os.path.join(folder, name))
    seen: list[str] = []
    for c in candidates:
        c = os.path.normpath(c)
        if os.path.isfile(c) and c not in seen:
            seen.append(c)
    return seen


def template_definitions(index: ProjectIndex, name: str) -> list[Location]:
    return [Location(f, 0, 0, None, f"template {name}") for f in template_files(index, name)]


def _asset_definitions(index: ProjectIndex, name: str) -> list[Location]:
    if index.root is None or not name:
        return []
    out = []
    for base in ("public", "assets", ""):
        p = os.path.normpath(os.path.join(index.root, base, name.lstrip("/")))
        if os.path.isfile(p):
            out.append(Location(p, 0, 0, None, name))
    return out[:1]


# -- extensions -----------------------------------------------------------------------------------
# also the names of Twig 1 / 2 (``new \\Twig_SimpleFunction('x', …)``)
_KIND_CLASS = {
    "function": r"(?:TwigFunction|Twig_SimpleFunction|Twig_Function)",
    "filter": r"(?:TwigFilter|Twig_SimpleFilter|Twig_Filter)",
    "test": r"(?:TwigTest|Twig_SimpleTest|Twig_Test)",
}
_ATTR_CLASS = {"function": "AsTwigFunction", "filter": "AsTwigFilter", "test": "AsTwigTest"}


def _vendor_twig(index: ProjectIndex) -> list[str]:
    def keep(p: str) -> bool:
        if not p.endswith(".php") or "/DependencyInjection/" in p:
            return False  # (a bundle's …Extension.php there loads its config: no Twig)
        base = p.rsplit("/", 1)[-1]
        return (
            base.endswith(("Extension.php", "Runtime.php"))
            or "/Twig/" in p
            or "/twig/twig/src/" in p
        )

    return index.vendor_files("twig-extensions", keep)


def _project_php(index: ProjectIndex) -> list[str]:
    if index.root is None:
        return []
    src = os.path.join(index.root, "src") + os.sep
    files = [
        f for f in index.files((".php",)) if not f.startswith(os.path.join(index.root, "public"))
    ]
    return sorted(files, key=lambda f: (not f.startswith(src), f))


def extension_definitions(index: ProjectIndex, kind: str, name: str) -> list[Location]:
    """Where the Twig ``kind`` (function / filter / test) ``name`` is registered."""
    n = re.escape(name)
    reg = re.compile(
        r"new\s+(?:\\?[\w\\]*\\)?"
        + _KIND_CLASS[kind]
        + r"\s*\(\s*(?:name\s*:\s*)?(['\"])("
        + n
        + r")\1"
    )
    attr = re.compile(
        r"#\[\s*(?:\\?[\w\\]*\\)?"
        + _ATTR_CLASS[kind]
        + r"\s*\(\s*(?:name\s*:\s*)?(['\"])("
        + n
        + r")\1"
    )
    project = _project_php(index)
    for group in (project, _vendor_twig(index)):
        out: list[Location] = []
        for f in group:
            text = index.read(f)
            if text is None or name not in text or "Twig" not in text:
                continue
            for m in reg.finditer(text):
                out.append(
                    _callable_target(index, f, text, m)
                    or location(f, text, m.start(2), m.end(2), f"Twig {kind} {name}")
                )
            for m in attr.finditer(text):
                fm = re.compile(r"\bfunction\s+(\w+)\s*\(").search(text, m.end())
                if fm is not None:
                    out.append(location(f, text, fm.start(1), fm.end(1), f"Twig {kind} {name}"))
                else:
                    out.append(location(f, text, m.start(2), m.end(2), f"Twig {kind} {name}"))
        if out:
            return out
    return []


_CALLABLES = (
    re.compile(r"\s*,\s*\[\s*(\$this|self::class|static::class)\s*,\s*['\"](\w+)['\"]"),
    re.compile(r"\s*,\s*\[\s*([\w\\]+)::class\s*,\s*['\"](\w+)['\"]"),
    re.compile(r"\s*,\s*(\$this)->(\w+)\s*\(\s*\.\.\.\s*\)"),
    re.compile(r"\s*,\s*(self|static|[\w\\]+)::(\w+)\s*\(\s*\.\.\.\s*\)"),
    re.compile(r"\s*,\s*['\"]([\w\\]+)::(\w+)['\"]"),
    re.compile(r"\s*,\s*['\"]()([\w\\]+)['\"]"),
)


def _callable_target(
    index: ProjectIndex, path: str, text: str, m: re.Match[str]
) -> Location | None:
    """The method (function) a ``new TwigFunction('name', callable)`` points at."""
    from untitled3000.core.definitions import php as phpmod

    for pattern in _CALLABLES:
        c = pattern.match(text, m.end())
        if c is None:
            continue
        owner, method = c.group(1), c.group(2)
        ctx = phpmod.file_context(path, text)
        if owner in ("$this", "self::class", "static::class", "self", "static"):
            fm = re.compile(r"\bfunction\s+(" + re.escape(method) + r")\s*\(", re.I).search(text)
            if fm is not None:
                return location(path, text, fm.start(1), fm.end(1), f"{method}()")
            # inherited: the class's parents
            cls = re.search(r"^\s*(?:(?:abstract|final)\s+)*class\s+(\w+)", text, re.M)
            if cls is not None:
                fq = ctx.resolve(cls.group(1))
                hit = phpmod.find_member(index, fq, method, ("method",))
                if hit is not None:
                    return phpmod._symbol_location(hit[0], hit[1], f"{hit[0].fqcn}::{method}")
            return None
        if owner == "":
            fname = method.rsplit("\\", 1)[-1]
            fm = re.compile(r"^\s*function\s+(" + re.escape(fname) + r")\s*\(", re.M).search(text)
            if fm is not None:
                return location(path, text, fm.start(1), fm.end(1), f"{fname}()")
            return None
        hit = phpmod.find_member(index, ctx.resolve(owner), method, ("method",))
        if hit is not None:
            return phpmod._symbol_location(hit[0], hit[1], f"{hit[0].fqcn}::{method}")
        return None
    return None


# -- macros and blocks ----------------------------------------------------------------------------
def _macro_definitions(
    index: ProjectIndex, path: str, text: str, alias: str | None, name: str
) -> list[Location]:
    pattern = re.compile(r"\{%-?\s*macro\s+(" + re.escape(name) + r")\s*\(")
    sources: list[tuple[str, str]] = []
    if alias in (None, "_self"):
        sources.append((path, text))
    if alias not in (None, "_self"):
        for m in re.finditer(
            r"\{%-?\s*import\s+(['\"])([^'\"]+)\1\s+as\s+" + re.escape(alias) + r"\b", text
        ):
            sources += [(f, index.read(f) or "") for f in template_files(index, m.group(2))]
        if re.search(r"\{%-?\s*import\s+_self\s+as\s+" + re.escape(alias) + r"\b", text):
            sources.append((path, text))
    else:
        for m in re.finditer(r"\{%-?\s*from\s+(['\"])([^'\"]+)\1\s+import\s+([^%]+)%", text):
            names = [p.strip().split(" as ") for p in m.group(3).split(",")]
            for parts in names:
                if (parts[-1].strip() if parts else "") == name:
                    real = parts[0].strip()
                    pattern = re.compile(r"\{%-?\s*macro\s+(" + re.escape(real) + r")\s*\(")
                    sources += [(f, index.read(f) or "") for f in template_files(index, m.group(2))]
    out = []
    for f, t in sources:
        for mm in pattern.finditer(t):
            out.append(location(f, t, mm.start(1), mm.end(1), f"macro {name}"))
    return out


_EXTENDS = re.compile(r"\{%-?\s*extends\s+(['\"])([^'\"]+)\1")


def _block_definitions(index: ProjectIndex, text: str, name: str) -> list[Location]:
    seen: set[str] = set()
    current = text
    for _ in range(10):
        m = _EXTENDS.search(current)
        if m is None:
            return []
        files = template_files(index, m.group(2))
        if not files or files[0] in seen:
            return []
        f = files[0]
        seen.add(f)
        current = index.read(f) or ""
        bm = re.search(r"\{%-?\s*block\s+(" + re.escape(name) + r")\b", current)
        if bm is not None:
            return [location(f, current, bm.start(1), bm.end(1), f"block {name}")]
    return []


# -- the entry point ------------------------------------------------------------------------------
def definitions(index: ProjectIndex, path: str, text: str, offset: int) -> list[Location]:
    region = _twig_region(text, offset)
    if region is None:
        return markup.definitions(index, path, text, offset, "twig")
    a, b, kind = region
    s = _string_in(text, a + 2, b, offset)
    if s is not None:
        found = _string_definitions(index, text, s, a)
        # ``class="btn {{ active ? 'is-active' }}"``: a class name in a Twig string
        return found or markup.definitions(index, path, text, offset, "twig")
    tok = token_at(text, offset, r"\w")
    if tok is None:
        return []
    ta, tb = tok
    word = text[ta:tb]
    before = text[a + 2 : ta]
    after = text[tb:b]
    tag = re.match(r"\s*-?\s*(\w+)", text[a + 2 : b])
    tag_name = tag.group(1) if (tag and kind == "{%") else ""

    if tag_name == "block" and re.search(r"block\s+$", before):
        return _block_definitions(index, text, word)
    if kind == "{%" and before.strip("- \t") == "":
        return []  # the tag's own name ({% if %})
    if re.search(r"\|\s*$", before):
        return extension_definitions(index, "filter", word)
    if (
        kind == "{%"
        and tag_name in ("filter", "apply")
        and re.search(r"(?:filter|apply)\s+$", before)
    ):
        return extension_definitions(index, "filter", word)
    if re.search(r"\bis\s+(?:not\s+)?(?:\w+\s+)?$", before) and not after.lstrip().startswith("("):
        return extension_definitions(index, "test", word)
    if after.lstrip().startswith("("):
        dot = re.search(r"(\w+)\s*\.\s*$", before)
        if dot is not None:
            return _macro_definitions(index, path, text, dot.group(1), word)
        if re.search(r"\.\s*$", before):
            return []
        macros = _macro_definitions(index, path, text, None, word)
        if macros:
            return macros
        return extension_definitions(index, "function", word)
    if re.search(r"\bis\s+(?:not\s+)?$", before):
        return extension_definitions(index, "test", word)
    return []


def _string_definitions(
    index: ProjectIndex, text: str, s: tuple[int, int], tag_start: int
) -> list[Location]:
    sa, sb = s
    value = text[sa:sb]
    before = text[tag_start : sa - 1]
    if routes.route_call_before(before):
        return routes.route_definitions(index, value)
    if template_call_before(before) or value.endswith(".twig"):
        return template_definitions(index, value)
    if _ASSET_CALL.search(before):
        return _asset_definitions(index, value)
    if _STIMULUS_CALL.search(before):
        return markup.stimulus_controller(index, value)
    m = _STIMULUS_ACTION_2ND.search(before)
    if m is not None:
        return markup.stimulus_method(index, m.group(2), value)
    # a message key: 'a.b.c'|trans, t('a.b.c') — or any string that is one (a variable
    # translated later: {% set label = 'a.b.c' %})
    after = text[sb + 1 : sb + 300]
    if (
        translations.is_twig_trans(after)
        or translations.is_trans_call(before)
        or translations.looks_like_key(value)
    ):
        return translations.key_definitions(index, value, translations.twig_domain(text, after))
    return []
