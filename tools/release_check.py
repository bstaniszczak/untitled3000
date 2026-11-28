"""Release check: run by hand before tagging a release (docs/dev/packaging.md → Releases).

    uv run python tools/release_check.py v0.2.0            # check; print the release notes
    uv run python tools/release_check.py v0.2.0 --stamp    # first: Unreleased → [0.2.0] - today
    uv run python tools/release_check.py v0.2.0 --notes-file build/notes.md

Checks that

* the tag is ``v`` + ``[project] version`` of ``pyproject.toml`` (a semantic version);
* ``CHANGELOG.md`` has a ``## [X.Y.Z] - YYYY-MM-DD`` section that is not empty;

and prints that section — the GitHub Release notes
(``gh release create vX.Y.Z --notes-file <file> …``). ``--stamp`` first renames
``## [Unreleased]`` to ``## [X.Y.Z] - <today>`` and adds a fresh, empty ``Unreleased``
above it (commit that before tagging). Exit code 0 = ready, 1 = a problem (printed).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from untitled3000.core import changelog, semver  # noqa: E402

_DATED = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass(slots=True)
class Report:
    version: str = ""
    notes: str = ""
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def project_version(pyproject_text: str) -> str:
    return str(tomllib.loads(pyproject_text)["project"]["version"])


def check(tag: str, pyproject_text: str, changelog_text: str | None) -> Report:
    """All the checks, as data (no file access, no printing)."""
    report = Report()
    version = project_version(pyproject_text)
    report.version = version
    if semver.parse_tag(version) is None:
        report.problems.append(f"pyproject.toml version {version!r} is not a semantic version")
    if not tag.startswith("v"):
        report.problems.append(f"the tag must start with 'v' (v{version}), not {tag!r}")
    elif tag != f"v{version}":
        report.problems.append(f"tag {tag} does not match pyproject.toml version {version}")
    if changelog_text is None:
        report.problems.append("CHANGELOG.md is missing")
        return report
    log = changelog.parse(changelog_text)
    section = log.find(version)
    if section is None:
        hint = ""
        unreleased = log.unreleased
        if unreleased is not None and not unreleased.is_empty:
            hint = " (run with --stamp to release the Unreleased section)"
        report.problems.append(f"CHANGELOG.md has no '## [{version}] - YYYY-MM-DD' section{hint}")
        return report
    if section.date is None or not _DATED.match(section.date):
        report.problems.append(f"the {version} heading has no date: {section.heading!r}")
    else:
        try:
            dt.date.fromisoformat(section.date)
        except ValueError:
            report.problems.append(f"the {version} heading has an invalid date: {section.date}")
    if section.is_empty:
        report.problems.append(f"the {version} section of CHANGELOG.md is empty")
    report.notes = section.body.strip() + "\n"
    return report


def stamp(tag: str, pyproject_text: str, changelog_text: str, today: dt.date) -> str:
    """The changelog with ``Unreleased`` released as the pyproject version (``tag`` must
    match it)."""
    version = project_version(pyproject_text)
    if tag != f"v{version}":
        raise changelog.StampError(f"tag {tag} does not match pyproject.toml version {version}")
    return changelog.stamp(changelog_text, version, today.isoformat())


def _read(path: Path) -> str | None:
    try:
        with path.open(encoding="utf-8", newline="") as f:
            return f.read()
    except FileNotFoundError:
        return None


def main(argv: list[str] | None = None, *, root: Path = ROOT, today: dt.date | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument("tag", help="the release tag, e.g. v0.2.0")
    ap.add_argument(
        "--stamp",
        action="store_true",
        help="rename '## [Unreleased]' to '## [X.Y.Z] - <today>' first (and add a new one)",
    )
    ap.add_argument("--notes-file", type=Path, help="also write the release notes to this file")
    args = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # the notes are UTF-8 even when redirected
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(ValueError, OSError):
                reconfigure(encoding="utf-8")

    pyproject = (root / "pyproject.toml").read_text(encoding="utf-8")
    changelog_path = root / "CHANGELOG.md"
    text = _read(changelog_path)
    if args.stamp:
        if text is None:
            print("error: CHANGELOG.md is missing", file=sys.stderr)
            return 1
        try:
            text = stamp(args.tag, pyproject, text, today or dt.date.today())
        except changelog.StampError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        with changelog_path.open("w", encoding="utf-8", newline="") as f:
            f.write(text)
        print(
            f"stamped CHANGELOG.md: [Unreleased] -> [{project_version(pyproject)}]", file=sys.stderr
        )

    report = check(args.tag, pyproject, text)
    for p in report.problems:
        print(f"error: {p}", file=sys.stderr)
    if not report.ok:
        return 1
    if args.notes_file is not None:
        args.notes_file.parent.mkdir(parents=True, exist_ok=True)
        args.notes_file.write_text(report.notes, encoding="utf-8")
    sys.stdout.write(report.notes)
    print(f"ok: {args.tag} is ready to tag", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
