"""tools/release_check.py: tag vs pyproject version, the changelog section, stamping."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def rc() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "release_check", ROOT / "tools" / "release_check.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses look the module up
    spec.loader.exec_module(mod)
    return mod


PYPROJECT = '[project]\nname = "x"\nversion = "0.2.0"\n'
RELEASED = """# Changelog

## [Unreleased]

## [0.2.0] - 2027-01-15

### Added
- Two.

## [0.1.0] - 2026-12-01

- One.
"""
PENDING = """# Changelog

## [Unreleased]

### Added
- Two.

## [0.1.0] - 2026-12-01

- One.

[unreleased]: https://github.com/o/r/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/o/r/releases/tag/v0.1.0
"""


def test_ready_release_prints_its_notes(rc: ModuleType) -> None:
    report = rc.check("v0.2.0", PYPROJECT, RELEASED)
    assert report.ok, report.problems
    assert report.notes == "### Added\n- Two.\n"


def test_tag_mismatch(rc: ModuleType) -> None:
    report = rc.check("v0.3.0", PYPROJECT, RELEASED)
    assert report.problems == ["tag v0.3.0 does not match pyproject.toml version 0.2.0"]
    report = rc.check("0.2.0", PYPROJECT, RELEASED)
    assert "must start with 'v'" in report.problems[0]


def test_missing_section_or_changelog(rc: ModuleType) -> None:
    report = rc.check("v0.2.0", PYPROJECT, PENDING)
    assert len(report.problems) == 1 and "no '## [0.2.0] - YYYY-MM-DD'" in report.problems[0]
    assert "--stamp" in report.problems[0]
    assert rc.check("v0.2.0", PYPROJECT, None).problems == ["CHANGELOG.md is missing"]


def test_undated_or_empty_section(rc: ModuleType) -> None:
    undated = RELEASED.replace("## [0.2.0] - 2027-01-15", "## [0.2.0]")
    assert "has no date" in rc.check("v0.2.0", PYPROJECT, undated).problems[0]
    bad_date = RELEASED.replace("2027-01-15", "2027-02-31")
    assert "invalid date" in rc.check("v0.2.0", PYPROJECT, bad_date).problems[0]
    empty = RELEASED.replace("### Added\n- Two.\n", "")
    assert "is empty" in rc.check("v0.2.0", PYPROJECT, empty).problems[0]


def test_stamp_then_check(rc: ModuleType) -> None:
    out = rc.stamp("v0.2.0", PYPROJECT, PENDING, dt.date(2027, 1, 15))
    assert "## [Unreleased]\n\n## [0.2.0] - 2027-01-15\n\n### Added" in out
    assert "[unreleased]: https://github.com/o/r/compare/v0.2.0...HEAD" in out
    assert "[0.2.0]: https://github.com/o/r/compare/v0.1.0...v0.2.0" in out
    assert rc.check("v0.2.0", PYPROJECT, out).ok
    with pytest.raises(ValueError, match="does not match"):
        rc.stamp("v9.0.0", PYPROJECT, PENDING, dt.date(2027, 1, 15))
    with pytest.raises(ValueError, match="already has a section"):
        rc.stamp("v0.2.0", PYPROJECT, out, dt.date(2027, 1, 16))


def test_main_stamps_writes_notes_and_exit_codes(
    rc: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    log = tmp_path / "CHANGELOG.md"
    log.write_bytes(PENDING.replace("\n", "\r\n").encode())
    today = dt.date(2027, 1, 15)
    assert rc.main(["v0.2.0"], root=tmp_path, today=today) == 1
    assert "no '## [0.2.0]" in capsys.readouterr().err
    notes = tmp_path / "out" / "notes.md"
    code = rc.main(["v0.2.0", "--stamp", "--notes-file", str(notes)], root=tmp_path, today=today)
    assert code == 0
    captured = capsys.readouterr()
    assert captured.out == "### Added\n- Two.\n" and "ready to tag" in captured.err
    assert notes.read_text(encoding="utf-8") == "### Added\n- Two.\n"
    stamped = log.read_bytes().decode()
    assert "## [0.2.0] - 2027-01-15\r\n" in stamped and "\r\n\n" not in stamped  # CRLF kept
    assert rc.main(["v0.2.0", "--stamp"], root=tmp_path, today=today) == 1  # twice: refused
    assert rc.main(["v0.2.0"], root=tmp_path, today=today) == 0


def test_package_version_comes_from_pyproject() -> None:
    import tomllib
    from pathlib import Path

    import untitled3000

    data = tomllib.loads(
        (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    )
    assert untitled3000.__version__ == data["project"]["version"]
