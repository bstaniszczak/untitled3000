"""Semantic versions (https://semver.org) for plugins: manifests, git tags, update checks.

* :func:`parse` — ``"1.2.3"``, ``"1.2.3-rc.1"``, ``"1.2.3+build"`` → :class:`Version`
  (a leading ``v`` is accepted: ``"v1.2.3"``); anything else → :class:`SemverError`.
* :func:`parse_tag` — like :func:`parse` but ``None`` for tags that are not versions
  (``latest``, ``release-2024``), so a tag list can be filtered.
* :func:`newest` — the highest version among tag names; pre-releases are skipped unless
  asked for (an install pinned to a pre-release still compares against everything).
* The editor's own version between releases is a PEP 440 **development release**
  (``0.2.0.dev0`` in ``pyproject.toml``): :func:`parse` reads it as the pre-release
  ``0.2.0-dev.0`` (:func:`is_development`), so it sorts before ``0.2.0`` — an installed
  development build is offered the release.

Ordering follows semver §11: numeric core, then a pre-release sorts *before* its release;
pre-release identifiers compare numerically when both are numbers, else as text, a numeric
identifier sorts before a text one, and a longer list wins when the common part is equal.
Build metadata never affects ordering (or equality). One exception, as in PEP 440: a
pre-release whose first identifier is exactly ``dev`` (``-dev``, ``-dev.3``) sorts before
every other pre-release of the same core (``1.0.0-dev.3`` < ``1.0.0-alpha`` <
``1.0.0-rc.1`` < ``1.0.0``). Other identifiers that merely start with ``dev`` (``-devel``,
``-dev3``) are plain text and compare as such.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

_RE = re.compile(
    r"^[vV]?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+(?P<build>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$"
)
#: PEP 440 development release of a release core: ``0.2.0.dev0`` (normalised spelling)
_PEP440_DEV = re.compile(
    r"^[vV]?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"\.dev(?P<dev>0|[1-9]\d*)$"
)
DEV = "dev"


class SemverError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Version:
    major: int
    minor: int
    patch: int
    pre: tuple[str, ...] = ()
    build: tuple[str, ...] = field(default=(), compare=False)

    @property
    def is_prerelease(self) -> bool:
        return bool(self.pre)

    @property
    def is_development(self) -> bool:
        """A development version (first pre-release identifier exactly ``dev``: ``-dev``,
        ``-dev.N``, PEP 440 ``.devN``): a build between releases."""
        return bool(self.pre) and self.pre[0] == DEV

    def _key(self) -> tuple[object, ...]:
        # a release (no pre) sorts after every pre-release of the same core
        idents = [_ident_key(p) for p in self.pre]
        if idents and self.pre[0] == DEV:  # PEP 440: dev before alpha / beta / rc
            idents[0] = (-1, 0, DEV)
        pre_key: tuple[object, ...] = (1,) if not self.pre else (0, *idents)
        return (self.major, self.minor, self.patch, pre_key)

    def __lt__(self, other: Version) -> bool:
        return self._key() < other._key()

    def __le__(self, other: Version) -> bool:
        return self._key() <= other._key()

    def __gt__(self, other: Version) -> bool:
        return self._key() > other._key()

    def __ge__(self, other: Version) -> bool:
        return self._key() >= other._key()

    def __str__(self) -> str:
        s = f"{self.major}.{self.minor}.{self.patch}"
        if self.pre:
            s += "-" + ".".join(self.pre)
        if self.build:
            s += "+" + ".".join(self.build)
        return s


def _ident_key(ident: str) -> tuple[int, int, str]:
    # numeric identifiers sort before alphanumeric ones; numbers compare as numbers
    if ident.isdigit():
        return (0, int(ident), "")
    return (1, 0, ident)


#: longer texts are not versions: a hostile tag of thousands of digits would make ``int()``
#: raise ValueError (Python's limit on digits) instead of SemverError
MAX_LENGTH = 256


def parse(text: str) -> Version:
    if len(text) > MAX_LENGTH:
        raise SemverError(f"not a semantic version (longer than {MAX_LENGTH} characters)")
    m = _RE.match(text.strip())
    if m is None:
        d = _PEP440_DEV.match(text.strip())
        if d is not None:  # 0.2.0.dev0 → 0.2.0-dev.0
            return Version(int(d["major"]), int(d["minor"]), int(d["patch"]), (DEV, d["dev"]))
        raise SemverError(f"not a semantic version (x.y.z): {text!r}")
    pre = tuple(m.group("pre").split(".")) if m.group("pre") else ()
    for p in pre:
        if p.isdigit() and len(p) > 1 and p.startswith("0"):
            raise SemverError(f"leading zero in a numeric pre-release identifier: {text!r}")
    build = tuple(m.group("build").split(".")) if m.group("build") else ()
    return Version(int(m.group("major")), int(m.group("minor")), int(m.group("patch")), pre, build)


def is_valid(text: str) -> bool:
    try:
        parse(text)
    except SemverError:
        return False
    return True


def is_development(text: str) -> bool:
    """``text`` is a development version (``0.2.0.dev0``, ``0.2.0-dev.1``)."""
    v = parse_tag(text)
    return v is not None and v.is_development


def parse_tag(tag: str) -> Version | None:
    """The version a git tag name stands for (``v1.2.3`` / ``1.2.3``), else ``None``."""
    try:
        return parse(tag)
    except SemverError:
        return None


def newest(tags: Iterable[str], *, include_prerelease: bool = False) -> str | None:
    """The tag name with the highest version (``None``: no version tags). Pre-releases only
    with ``include_prerelease``. Two spellings of one version (``v1.0.0`` and ``1.0.0``):
    the first one listed wins."""
    best: tuple[Version, str] | None = None
    for tag in tags:
        v = parse_tag(tag)
        if v is None or (v.is_prerelease and not include_prerelease):
            continue
        if best is None or v > best[0]:
            best = (v, tag)
    return best[1] if best else None


def is_newer(candidate: str, current: str) -> bool:
    """``candidate`` is a higher version than ``current`` (both tag names or versions);
    False when either is not a version."""
    a, b = parse_tag(candidate), parse_tag(current)
    return a is not None and b is not None and a > b
