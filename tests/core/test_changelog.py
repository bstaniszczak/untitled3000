from __future__ import annotations

import pytest

from untitled3000.core import changelog
from untitled3000.core.changelog import StampError

LOG = """# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added
- Something not released yet.

## [0.3.0] - 2027-02-01

### Added
- Three.

```text
## [9.9.9] - 2000-01-01   <- inside a code block: not a section
```

## [0.2.0-rc.1] - 2027-01-10

- A pre-release.

## [0.2.0] - 2027-01-15

### Fixed
- Two.

## 0.1.0 - 2026-12-01

- First public version.

[unreleased]: https://github.com/o/r/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/o/r/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/o/r/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/o/r/releases/tag/v0.1.0
"""


def test_parse_sections_preamble_and_link_refs() -> None:
    log = changelog.parse(LOG)
    assert log.preamble.startswith("# Changelog") and log.preamble.endswith("1.1.0/).")
    assert [s.name for s in log.sections] == ["Unreleased", "0.3.0", "0.2.0-rc.1", "0.2.0", "0.1.0"]
    assert [s.date for s in log.sections] == [
        None,
        "2027-02-01",
        "2027-01-10",
        "2027-01-15",
        "2026-12-01",
    ]
    assert log.sections[0].is_unreleased and not log.sections[0].is_empty
    assert "9.9.9" in log.sections[1].body  # the fenced heading stays in 0.3.0's text
    assert len(log.link_refs) == 4 and log.link_refs[0].startswith("[unreleased]:")
    assert not any(ln.startswith("[") for ln in log.sections[-1].body.splitlines())


def test_find_and_section_text() -> None:
    log = changelog.parse(LOG)
    assert log.find("v0.2.0") is log.sections[3]
    assert log.find("unreleased") is log.unreleased
    assert log.find("1.0.0") is None and log.find("nope") is None
    assert changelog.section_text(LOG, "0.2.0") == "### Fixed\n- Two."
    assert changelog.section_text(LOG, "0.1.0") == "- First public version."
    assert changelog.section_text(LOG, "5.0.0") is None
    assert changelog.versions(LOG) == ["0.3.0", "0.2.0-rc.1", "0.2.0", "0.1.0"]


def test_newer_than_keeps_preamble_newer_sections_and_links() -> None:
    out = changelog.newer_than(LOG, "0.1.0", "0.2.0")
    assert out is not None
    assert out.startswith("# Changelog")
    assert "## [0.2.0] - 2027-01-15" in out and "## [0.2.0-rc.1]" in out
    assert "## [0.3.0]" not in out  # newer than the running version
    assert "Unreleased" not in out and "## 0.1.0" not in out
    assert out.rstrip().endswith("[0.1.0]: https://github.com/o/r/releases/tag/v0.1.0")
    every = changelog.newer_than(LOG, "0.1.0")
    assert every is not None and "## [0.3.0]" in every and "## [0.2.0]" in every


def test_newer_than_nothing_new() -> None:
    assert changelog.newer_than(LOG, "0.3.0") is None
    assert changelog.newer_than(LOG, "garbage") is None
    assert changelog.newer_than("# Changelog\n", "0.1.0") is None


def test_crlf_changelog() -> None:
    log = changelog.parse(LOG.replace("\n", "\r\n"))
    assert changelog.section_text(LOG.replace("\n", "\r\n"), "0.2.0") == "### Fixed\n- Two."
    assert log.sections[1].heading == "## [0.3.0] - 2027-02-01"


def test_stamp_releases_unreleased_and_moves_compare_links() -> None:
    out = changelog.stamp(LOG, "0.4.0", "2027-03-01")
    log = changelog.parse(out)
    assert [s.name for s in log.sections][:3] == ["Unreleased", "0.4.0", "0.3.0"]
    assert log.unreleased is not None and log.unreleased.is_empty
    assert log.sections[1].date == "2027-03-01"
    assert log.sections[1].body == "### Added\n- Something not released yet."
    assert "[unreleased]: https://github.com/o/r/compare/v0.4.0...HEAD" in out
    assert "[0.4.0]: https://github.com/o/r/compare/v0.3.0...v0.4.0" in out
    # nothing else changed
    assert (
        out.replace("## [Unreleased]\n\n## [0.4.0] - 2027-03-01", "## [Unreleased]").replace(
            "compare/v0.4.0...HEAD\n[0.4.0]: https://github.com/o/r/compare/v0.3.0...v0.4.0",
            "compare/v0.3.0...HEAD",
        )
        == LOG
    )


def test_stamp_keeps_crlf_and_works_without_links() -> None:
    text = "# Changelog\r\n\r\n## [Unreleased]\r\n\r\n- New.\r\n"
    out = changelog.stamp(text, "0.1.0", "2026-12-01")
    assert (
        out == "# Changelog\r\n\r\n## [Unreleased]\r\n\r\n## [0.1.0] - 2026-12-01\r\n\r\n- New.\r\n"
    )


@pytest.mark.parametrize(
    ("text", "version", "date", "message"),
    [
        (LOG, "0.3.0", "2027-03-01", "already has a section"),
        ("# Changelog\n\n## [0.1.0] - 2026-12-01\n- x\n", "0.2.0", "2027-01-01", "has no"),
        (
            "# Changelog\n\n## [Unreleased]\n\n## [0.1.0] - 2026-12-01\n- x\n",
            "0.2.0",
            "2027-01-01",
            "empty",
        ),
        (LOG, "four", "2027-03-01", "not a semantic version"),
        (LOG, "0.4.0", "March", "not a YYYY-MM-DD"),
    ],
)
def test_stamp_refuses(text: str, version: str, date: str, message: str) -> None:
    with pytest.raises(StampError, match=message):
        changelog.stamp(text, version, date)
