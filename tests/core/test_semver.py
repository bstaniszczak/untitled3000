from __future__ import annotations

import itertools

import pytest

from untitled3000.core import semver
from untitled3000.core.semver import SemverError, Version


def test_parse_accepts_v_prefix_prerelease_and_build() -> None:
    assert semver.parse("1.2.3") == Version(1, 2, 3)
    assert semver.parse("v1.2.3") == Version(1, 2, 3)
    v = semver.parse("2.0.0-rc.1+build.5")
    assert v.pre == ("rc", "1") and v.build == ("build", "5") and v.is_prerelease
    assert str(v) == "2.0.0-rc.1+build.5"


@pytest.mark.parametrize("bad", ["1.2", "1.2.3.4", "01.2.3", "1.2.3-", "x1.2.3", "1.2.3-01", ""])
def test_parse_rejects(bad: str) -> None:
    with pytest.raises(SemverError):
        semver.parse(bad)
    assert semver.parse_tag(bad) is None


def test_ordering_follows_semver_spec() -> None:
    chain = [
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.beta",
        "1.0.0-beta",
        "1.0.0-beta.2",
        "1.0.0-beta.11",
        "1.0.0-rc.1",
        "1.0.0",
        "1.0.1",
        "1.10.0",
        "2.0.0",
    ]
    versions = [semver.parse(s) for s in chain]
    assert versions == sorted(reversed(versions))
    for a, b in itertools.pairwise(versions):
        assert a < b and b > a and a <= b and not a >= b


def test_build_metadata_is_ignored_for_equality() -> None:
    assert semver.parse("1.0.0+a") == semver.parse("1.0.0+b")


def test_newest_skips_prereleases_and_non_versions() -> None:
    tags = ["latest", "v1.2.0", "v1.10.0", "v2.0.0-rc.1", "1.9.9", "release-2024"]
    assert semver.newest(tags) == "v1.10.0"
    assert semver.newest(tags, include_prerelease=True) == "v2.0.0-rc.1"
    assert semver.newest(["latest", "main"]) is None
    assert semver.newest([]) is None


def test_is_newer() -> None:
    assert semver.is_newer("v1.2.0", "v1.1.9")
    assert not semver.is_newer("v1.2.0", "1.2.0")
    assert not semver.is_newer("main", "v1.0.0")


# -- the editor's development versions (PEP 440 X.Y.Z.devN) -------------------------------------
def test_pep440_development_version() -> None:
    from untitled3000.core import semver as sv

    v = sv.parse("0.2.0.dev0")
    assert (v.major, v.minor, v.patch, v.pre) == (0, 2, 0, ("dev", "0"))
    assert str(v) == "0.2.0-dev.0" and v.is_development and v.is_prerelease
    assert sv.is_development("0.2.0.dev0") and sv.is_development("v1.0.0-dev.3")
    assert not sv.is_development("0.2.0") and not sv.is_development("0.2.0-rc.1")
    assert not sv.is_development("nonsense")
    # an installed development build is offered the release, never an older one
    assert sv.is_newer("v0.2.0", "0.2.0.dev0")
    assert not sv.is_newer("v0.1.1", "0.2.0.dev0")
    assert sv.is_newer("0.2.0.dev1", "0.2.0.dev0")
    # PEP 440: dev before alpha / beta / rc
    assert sv.parse("1.0.0.dev5") < sv.parse("1.0.0-alpha") < sv.parse("1.0.0-rc.1")
    for bad in ("0.2.0.dev", "0.2.dev0", "0.2.0.dev01x", "0.2.0dev0"):
        assert sv.parse_tag(bad) is None, bad


def test_a_huge_version_is_not_a_version() -> None:
    from untitled3000.core.plugin_source import newest_tag

    huge = "1.0." + "9" * 5000  # more digits than int() converts
    with pytest.raises(semver.SemverError, match="longer than"):
        semver.parse(huge)
    assert semver.parse_tag("v" + huge) is None
    # one hostile tag never breaks a plugin's update check
    assert newest_tag(["v1.0.0", "v" + huge, "v1.0.0-" + "1" * 5000], "") == "v1.0.0"
