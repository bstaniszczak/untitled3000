"""One version, every installer's spelling of it.

The single source is ``[project] version`` in ``pyproject.toml`` (semver:
``MAJOR.MINOR.PATCH[-PRERELEASE][+BUILD]``; ``untitled3000.__version__`` must match — a test
checks it). The build scripts ask this module for the form each package format needs:

    python packaging/versions.py            # all fields as KEY=VALUE lines
    python packaging/versions.py windows    # one field

* ``semver``   — file names, Inno ``AppVersion`` (shown in Apps & Features), AppImage name;
* ``windows``  — 4-part numeric ``VersionInfoVersion`` (exe / installer resources):
  ``1.2.3.65535`` for a release, ``1.2.3.<rank>`` for a pre-release (dev < alpha < beta < rc),
  so the numeric form sorts like semver;
* ``debian``   — ``1.2.3~rc.1`` (``~`` sorts before the release, so apt upgrades from a
  pre-release to the release);
* ``mac_short`` / ``mac_build`` — ``CFBundleShortVersionString`` / ``CFBundleVersion``
  (three integers; macOS cannot express pre-releases there).

Between releases the version is a PEP 440 development release, ``X.Y.Z.devN``: it is
spelled ``X.Y.Z-dev.N`` here (Windows ``X.Y.Z.1<N>``, Debian ``X.Y.Z~dev.N``).

Pure Python 3.11+ (``tomllib``), no dependencies: runs before any environment exists.
"""

from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_SEMVER = re.compile(
    r"^(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?(?:\+(?P<build>[0-9A-Za-z.-]+))?$"
)
_PRE_RANK = {"dev": 1, "a": 2, "alpha": 2, "b": 3, "beta": 3, "pre": 3, "rc": 4}
RELEASE_QUAD = 65535
_PEP440_DEV = re.compile(r"^(\d+\.\d+\.\d+)\.dev(\d+)$")


@dataclass(frozen=True, slots=True)
class Versions:
    semver: str
    major: int
    minor: int
    patch: int
    pre: str | None

    @property
    def core(self) -> str:
        return f"{self.major}.{self.minor}.{self.patch}"

    @property
    def windows(self) -> str:
        return f"{self.core}.{self.quad}"

    @property
    def quad(self) -> int:
        if self.pre is None:
            return RELEASE_QUAD
        parts = self.pre.split(".")
        rank = _PRE_RANK.get(parts[0].lower(), 1)
        nums = [int(p) for p in parts[1:] if p.isdigit()]
        n = min(nums[0], 999) if nums else 0
        return rank * 1000 + n

    @property
    def debian(self) -> str:
        return self.core if self.pre is None else f"{self.core}~{self.pre.replace('-', '.')}"

    @property
    def mac_short(self) -> str:
        return self.core

    @property
    def mac_build(self) -> str:
        return self.core

    def fields(self) -> dict[str, str]:
        return {
            "semver": self.semver,
            "windows": self.windows,
            "debian": self.debian,
            "mac_short": self.mac_short,
            "mac_build": self.mac_build,
        }


def parse(version: str) -> Versions:
    dev = _PEP440_DEV.match(version.strip())
    if dev is not None:  # 0.2.0.dev0 (pyproject between releases) → 0.2.0-dev.0
        version = f"{dev[1]}-dev.{dev[2]}"
    m = _SEMVER.match(version.strip())
    if m is None:
        raise ValueError(f"not a semantic version: {version!r}")
    semver = version.strip().split("+", 1)[0]  # build metadata never reaches installers
    return Versions(semver, int(m["major"]), int(m["minor"]), int(m["patch"]), m["pre"])


def project_version(pyproject: Path = ROOT / "pyproject.toml") -> str:
    """The version to build: ``pyproject.toml``'s, or ``U3K_BUILD_VERSION`` when set — only
    for testing installers (e.g. an update from vN to vN+1 without a release commit)."""
    override = os.environ.get("U3K_BUILD_VERSION", "").strip()
    if override:
        return override
    with pyproject.open("rb") as f:
        return str(tomllib.load(f)["project"]["version"])


def main(argv: list[str]) -> int:
    v = parse(project_version())
    fields = v.fields()
    if argv:
        print(fields[argv[0]])
    else:
        for k, val in fields.items():
            print(f"{k}={val}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
