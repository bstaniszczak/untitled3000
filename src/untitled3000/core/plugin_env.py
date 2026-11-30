"""Plugin environments: what a plugin needs from Python packages, and the plan to get it.

Pure logic behind ``services/plugin_env.py`` (which runs uv) and the plugin manager UI;
wx-free, no I/O. Test vectors: ``tests/vectors/plugin_env/``.

A plugin asks for packages in its ``plugin.json``::

    "requires": ["requests>=2.31", "sqlparse"],   // PEP 508 requirements
    "env": "plugin"                               // or "project"

* ``env: "plugin"`` (the default) — a **private virtual environment** of the plugin, created
  by the plugin manager with uv when the plugin is installed: ``uv pip install`` of
  ``requires``, or — when the plugin folder has a ``uv.lock`` next to its
  ``pyproject.toml`` — ``uv sync --frozen`` (repeatable versions; ``requires`` is then only
  informative).
* ``env: "project"`` — the packages must come from the **project's** environment (its
  ``.venv``); the editor never installs into it without asking (see the UI).

**Where** — ``<cache>/plugin-envs/<plugin name>/<key>/``: the key (:func:`env_key`) is a
hash of everything the environment is built from (mode, ``requires``, the lock and
``pyproject.toml`` digests, the editor's Python ``major.minor``), so a plugin update that
changes none of them keeps its environment, and any change builds a new one (the old one is
removed once the new one is ready). An environment is *ready* when its marker file
(:data:`MARKER`) holds its key — written last, after uv succeeded.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

type EnvKind = Literal["plugin", "project"]
type EnvMode = Literal["lock", "requires", ""]
type EnvAction = Literal["none", "keep", "create"]
type Choice = Literal["project", "plugin"]

ENV_KINDS: tuple[EnvKind, ...] = ("plugin", "project")
MARKER = "u3k-env.json"  # in the environment folder; holds {"key": …} once it is ready
REQUIREMENTS_FILE = "u3k-requirements.txt"  # what `uv pip install -r` got (requires mode)
LOCK_FILE = "uv.lock"
PYPROJECT_FILE = "pyproject.toml"
ENVS_DIR = "plugin-envs"  # under the user cache folder
KEY_LENGTH = 16

_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"
_ONE_VERSION = r"(?:~=|===|==|!=|<=|>=|<|>)\s*[A-Za-z0-9.*+!_-]+"
_REQUIREMENT_RE = re.compile(
    rf"""^\s*
    (?P<name>{_NAME})\s*
    (?:\[\s*(?P<extras>{_NAME}(?:\s*,\s*{_NAME})*)?\s*\])?\s*
    (?:
        (?P<versions>{_ONE_VERSION}(?:\s*,\s*{_ONE_VERSION})*)
      | \((?P<pversions>\s*{_ONE_VERSION}(?:\s*,\s*{_ONE_VERSION})*\s*)\)
      | @\s*(?P<url>[^\s;]+)
    )?\s*
    (?:;\s*(?P<marker>\S.*?))?\s*$""",
    re.VERBOSE,
)


@dataclass(frozen=True, slots=True)
class Requirement:
    """One parsed entry of ``requires`` (a PEP 508 subset: name, extras, version specifiers
    or ``@ <url>``, an environment marker)."""

    text: str  # as written, stripped
    name: str  # as written
    extras: tuple[str, ...] = ()
    specifier: str = ""  # ">=1,<2" (spaces removed), "" = any version
    url: str = ""
    marker: str = ""

    @property
    def key(self) -> str:
        """The normalised name (PEP 503) — what two spellings of a package share."""
        return normalize_name(self.name)

    @property
    def module(self) -> str:
        """The import name a package usually has (``python-dateutil`` → ``python_dateutil``;
        a guess — ``PyYAML`` is imported as ``yaml``): the import check at install time
        accepts it before the environment exists."""
        return self.key.replace("-", "_")


def normalize_name(name: str) -> str:
    """``Foo.Bar_baz`` → ``foo-bar-baz`` (PEP 503)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_requirement(text: str) -> Requirement | None:
    """``text`` as a :class:`Requirement`, None when it is not one. Options (``-e``,
    ``--index-url``), several lines and file paths are refused: ``requires`` names packages."""
    if "\n" in text or "\r" in text or text.lstrip().startswith("-"):
        return None
    m = _REQUIREMENT_RE.match(text)
    if m is None:
        return None
    extras = tuple(e.strip() for e in (m["extras"] or "").split(",") if e.strip())
    versions = m["versions"] or m["pversions"] or ""
    return Requirement(
        text.strip(),
        m["name"],
        extras,
        re.sub(r"\s+", "", versions),
        m["url"] or "",
        (m["marker"] or "").strip(),
    )


def requirement_modules(requires: Iterable[str]) -> set[str]:
    """:attr:`Requirement.module` of every valid requirement."""
    out: set[str] = set()
    for text in requires:
        req = parse_requirement(text)
        if req is not None:
            out.add(req.module)
    return out


def importable_names(entries: Iterable[str]) -> set[str]:
    """Top-level import names of a site-packages folder from its entry names: packages
    (folders), modules (``six.py``, ``_cffi_backend.cp315-win_amd64.pyd``) — not metadata
    (``*.dist-info``, ``*.egg-info``), ``__pycache__`` or ``.pth`` files."""
    out: set[str] = set()
    for name in entries:
        if name.startswith((".", "__")) or name.endswith((".dist-info", ".egg-info", ".pth")):
            continue
        stem = name.split(".", 1)[0]
        if "." in name and not name.endswith((".py", ".pyd", ".so")):
            continue
        if stem.isidentifier():
            out.add(stem)
    return out


# -- what a plugin needs ------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class EnvSpec:
    """What a plugin's environment is built from: its manifest's ``requires`` / ``env`` and
    the SHA-256 digests of its ``uv.lock`` / ``pyproject.toml`` (``""`` = no such file)."""

    requires: tuple[str, ...] = ()
    env: EnvKind = "plugin"
    lock_sha: str = ""
    pyproject_sha: str = ""

    @property
    def mode(self) -> EnvMode:
        """``"lock"`` (``uv sync --frozen``: a ``uv.lock`` *and* a ``pyproject.toml``),
        ``"requires"`` (``uv pip install``) or ``""`` (no packages needed)."""
        if self.lock_sha and self.pyproject_sha:
            return "lock"
        return "requires" if self.requires else ""

    @property
    def needed(self) -> bool:
        return self.mode != ""


def env_key(spec: EnvSpec, python: str) -> str:
    """The environment folder's name: the first :data:`KEY_LENGTH` hex digits of the
    SHA-256 of a canonical JSON text (keys sorted, no spaces, UTF-8) of ``{"mode",
    "python", "requires" (sorted; only in requires mode), "lock", "pyproject"}``. The
    order of ``requires`` and the ``env`` kind do not matter; ``python`` is the editor's
    ``major.minor``."""
    mode = spec.mode
    payload = {
        "mode": mode,
        "python": python,
        "requires": sorted(r.strip() for r in spec.requires) if mode == "requires" else [],
        "lock": spec.lock_sha if mode == "lock" else "",
        "pyproject": spec.pyproject_sha if mode == "lock" else "",
    }
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:KEY_LENGTH]


@dataclass(frozen=True, slots=True)
class EnvPlan:
    """What to do with a plugin's environments.

    * ``action``: ``"none"`` (no private environment wanted), ``"keep"`` (the ready
      environment ``key`` is up to date) or ``"create"`` (build ``key``; a half-built
      folder of that key is deleted first);
    * ``remove``: the other environment folders of the plugin, deleted right away
      (``none`` / ``keep``) or once the new one is ready (``create``)."""

    action: EnvAction
    key: str = ""
    mode: EnvMode = ""
    remove: tuple[str, ...] = ()


def plan_env(
    spec: EnvSpec, python: str, existing: Mapping[str, bool], *, private: bool = True
) -> EnvPlan:
    """The plan for one plugin. ``existing``: its environment folders (key → ready);
    ``private``: whether it should have a private environment at all (``env: "plugin"``,
    or ``env: "project"`` where the user chose a private one)."""
    if not spec.needed or not private:
        return EnvPlan("none", remove=tuple(sorted(existing)))
    key = env_key(spec, python)
    others = tuple(sorted(k for k in existing if k != key))
    if existing.get(key) is True:
        return EnvPlan("keep", key, spec.mode, others)
    return EnvPlan("create", key, spec.mode, others)


# -- venv layout --------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class VenvLayout:
    """Paths inside a virtual environment, relative to it, ``/``-separated."""

    python: str
    bin_dir: str
    site_packages: str


def venv_layout(*, windows: bool, python: str) -> VenvLayout:
    """Where a venv (made by uv / ``venv`` for Python ``major.minor``) keeps its
    interpreter, its scripts and its packages on that OS."""
    if windows:
        return VenvLayout("Scripts/python.exe", "Scripts", "Lib/site-packages")
    return VenvLayout("bin/python", "bin", f"lib/python{python}/site-packages")


# -- env: "project" -------------------------------------------------------------------------------
def missing_packages(requires: Iterable[str], installed: Iterable[str]) -> list[str]:
    """The requirements of ``requires`` whose package is not among the ``installed``
    distribution names (any spelling: names are normalised). Only the presence is checked —
    the versions in a project's environment are the project's business; requirements with
    an environment marker (``; sys_platform == "win32"``) are not checked."""
    have = {normalize_name(n) for n in installed}
    out: list[str] = []
    for text in requires:
        req = parse_requirement(text)
        if req is None or req.marker:
            continue
        if req.key not in have:
            out.append(req.text)
    return out


def remembered_choice(record: object, requires: Sequence[str]) -> Choice | None:
    """The answer remembered for a plugin in a project (``{"choice": "project" | "plugin",
    "requires": [...]}``) when it was given for the same ``requires`` (order ignored);
    None — ask again (no answer, or the plugin now needs other packages)."""
    if not isinstance(record, Mapping):
        return None
    choice = record.get("choice")  # pyright: ignore[reportUnknownMemberType]
    asked = record.get("requires")  # pyright: ignore[reportUnknownMemberType]
    if choice not in ("project", "plugin") or not isinstance(asked, list):
        return None
    if sorted(str(r).strip() for r in asked) != sorted(r.strip() for r in requires):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        return None
    return choice  # pyright: ignore[reportReturnType]
