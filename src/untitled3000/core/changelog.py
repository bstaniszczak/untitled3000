"""``CHANGELOG.md`` in the `Keep a Changelog <https://keepachangelog.com>`_ format.

The file starts with a title and a short preamble, then one ``##`` section per version,
newest first, and usually ends with link reference definitions for the headings::

    # Changelog
    ...
    ## [Unreleased]

    ## [0.2.0] - 2026-12-01
    ### Added
    - ...

    [unreleased]: https://github.com/o/r/compare/v0.2.0...HEAD
    [0.2.0]: https://github.com/o/r/compare/v0.1.0...v0.2.0

Pure text work, used by the editor (Help: What's New, the notice after an update) and by
``tools/release_check.py`` (release notes, stamping ``Unreleased`` with a version):

* :func:`parse` — the preamble, the sections and the link reference definitions;
* :func:`section_text` — one version's notes (the GitHub Release body);
* :func:`newer_than` — the changelog cut down to the versions after the one last seen;
* :func:`stamp` — ``## [Unreleased]`` → ``## [X.Y.Z] - <date>`` plus a fresh, empty
  ``Unreleased`` (and the compare links moved along when they follow GitHub's pattern).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from untitled3000.core import semver
from untitled3000.core.semver import Version

#: ``## [1.2.3] - 2026-12-01``, ``## [Unreleased]``, ``## 1.2.3 - 2026-12-01`` (no brackets)
_HEADING = re.compile(
    r"^##[ \t]+(?:\[(?P<bracketed>[^\]]+)\]|(?P<bare>[^\s\[\]]+))"
    r"(?:[ \t]+[-\u2013\u2014][ \t]+(?P<date>\d{4}-\d{2}-\d{2}))?(?P<rest>.*?)[ \t]*$"
)
#: ``[0.2.0]: https://…`` — a link reference definition (CommonMark)
_LINK_REF = re.compile(r"^[ ]{0,3}\[(?P<label>[^\]]+)\]:[ \t]*(?P<url>\S+)")
_FENCE = re.compile(r"^[ ]{0,3}(```|~~~)")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
UNRELEASED = "Unreleased"


@dataclass(frozen=True, slots=True)
class Section:
    """One ``##`` section: its heading line and the lines after it (up to the next one)."""

    name: str  # "0.2.0", "Unreleased" (as written in the heading)
    date: str | None  # "2026-12-01"
    heading: str  # the heading line as written
    body: str  # the text after the heading, without the trailing blank lines

    @property
    def version(self) -> Version | None:
        return semver.parse_tag(self.name)

    @property
    def is_unreleased(self) -> bool:
        return self.name.strip().casefold() == UNRELEASED.casefold()

    @property
    def is_empty(self) -> bool:
        return not self.body.strip()


@dataclass(frozen=True, slots=True)
class Changelog:
    preamble: str  # everything before the first section (title, introduction)
    sections: tuple[Section, ...]
    link_refs: tuple[str, ...]  # link reference definition lines at the end of the file

    def find(self, version: str) -> Section | None:
        """The section of ``version`` (``"1.2.3"`` / ``"v1.2.3"``; ``"Unreleased"``)."""
        if version.strip().casefold() == UNRELEASED.casefold():
            return next((s for s in self.sections if s.is_unreleased), None)
        wanted = semver.parse_tag(version)
        if wanted is None:
            return None
        return next((s for s in self.sections if s.version == wanted), None)

    @property
    def unreleased(self) -> Section | None:
        return next((s for s in self.sections if s.is_unreleased), None)


def parse(text: str) -> Changelog:
    """Split a changelog into preamble, sections and the trailing link definitions.

    Headings inside fenced code blocks are not sections. Link reference definitions are
    collected from the end of the file (after the last section's text) so that a cut-down
    copy (:func:`newer_than`) still resolves ``[0.2.0]`` heading links.
    """
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    in_fence = False
    starts: list[tuple[int, re.Match[str]]] = []
    for i, line in enumerate(lines):
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            m = _HEADING.match(line)
            if m is not None:
                starts.append((i, m))

    # trailing link reference definitions (and blank lines between them)
    end = len(lines)
    refs_from = end
    j = end - 1
    while j >= 0 and (not lines[j].strip() or _LINK_REF.match(lines[j])):
        if lines[j].strip():
            refs_from = j
        j -= 1
    last_section_line = starts[-1][0] if starts else -1
    if refs_from <= last_section_line:
        refs_from = end
    link_refs = tuple(ln for ln in lines[refs_from:] if ln.strip())

    preamble_end = starts[0][0] if starts else refs_from
    preamble = "\n".join(lines[:preamble_end]).rstrip()
    sections: list[Section] = []
    for k, (i, m) in enumerate(starts):
        stop = starts[k + 1][0] if k + 1 < len(starts) else refs_from
        body = "\n".join(lines[i + 1 : stop]).strip("\n").rstrip()
        name = (m.group("bracketed") or m.group("bare") or "").strip()
        sections.append(Section(name, m.group("date"), lines[i].rstrip(), body))
    return Changelog(preamble, tuple(sections), link_refs)


def section_text(text: str, version: str) -> str | None:
    """The notes of one version (the section body, without its heading), or ``None`` when
    the changelog has no such section."""
    sec = parse(text).find(version)
    return None if sec is None else sec.body


def versions(text: str) -> list[str]:
    """The released versions listed, in file order (``Unreleased`` and non-versions
    skipped)."""
    return [s.name for s in parse(text).sections if s.version is not None]


def newer_than(text: str, seen: str, current: str | None = None) -> str | None:
    """The changelog cut down to the versions after ``seen`` (and not after ``current``,
    when given): the preamble, those sections in file order and the link definitions.
    ``None`` when there is no such version (or ``seen`` is not a version)."""
    log = parse(text)
    low = semver.parse_tag(seen)
    high = semver.parse_tag(current) if current is not None else None
    if low is None:
        return None
    picked = [
        s
        for s in log.sections
        if (v := s.version) is not None and v > low and (high is None or v <= high)
    ]
    if not picked:
        return None
    parts = [log.preamble] if log.preamble else []
    parts += [f"{s.heading}\n\n{s.body}".rstrip() for s in picked]
    if log.link_refs:
        parts.append("\n".join(log.link_refs))
    return "\n\n".join(parts) + "\n"


class StampError(ValueError):
    pass


def stamp(text: str, version: str, date: str) -> str:
    """Release ``Unreleased`` as ``version``: its heading becomes ``## [X.Y.Z] - <date>``
    and a fresh, empty ``## [Unreleased]`` goes above it. A link definition
    ``[unreleased]: <base>/compare/<prev>...HEAD`` becomes ``<base>/compare/vX.Y.Z...HEAD``
    plus ``[X.Y.Z]: <base>/compare/<prev>...vX.Y.Z``. Line endings are kept.

    Raises :class:`StampError` when there is no ``Unreleased`` section, it is empty, or the
    version already has a section."""
    v = semver.parse_tag(version)
    if v is None:
        raise StampError(f"not a semantic version: {version!r}")
    if not _DATE.match(date):
        raise StampError(f"not a YYYY-MM-DD date: {date!r}")
    log = parse(text)
    if log.find(str(v)) is not None:
        raise StampError(f"CHANGELOG.md already has a section for {v}")
    unreleased = log.unreleased
    if unreleased is None:
        raise StampError("CHANGELOG.md has no '## [Unreleased]' section to stamp")
    if unreleased.is_empty:
        raise StampError("the '## [Unreleased]' section is empty: nothing to release")

    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    idx = lines.index(unreleased.heading) if unreleased.heading in lines else -1
    if idx < 0:  # the heading had trailing blanks stripped
        idx = next(i for i, ln in enumerate(lines) if ln.rstrip() == unreleased.heading)
    lines[idx : idx + 1] = [f"## [{UNRELEASED}]", "", f"## [{v}] - {date}"]

    tag = f"v{v}"
    for i, line in enumerate(lines):
        m = re.match(
            r"^(?P<lead>[ ]{0,3}\[unreleased\]:[ \t]*)(?P<base>\S+/compare/)(?P<prev>\S+?)"
            r"\.\.\.HEAD[ \t]*$",
            line,
            re.IGNORECASE,
        )
        if m is not None:
            lines[i] = f"{m['lead']}{m['base']}{tag}...HEAD"
            lines.insert(i + 1, f"[{v}]: {m['base']}{m['prev']}...{tag}")
            break
    return eol.join(lines)
