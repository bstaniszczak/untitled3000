"""Helpers for tests that run programs inside a real WSL distribution (``wsl_integration``).

They are skipped unless ``wsl.exe -l --running -q`` lists a distribution that has git: the
tests never boot a stopped distribution. Everything they create lives in
``/tmp/u3k-test-<random>`` inside that distribution and is removed afterwards.
"""

from __future__ import annotations

import functools
import secrets
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from untitled3000.core.paths import wsl_path
from untitled3000.core.wsl import INTERNAL_DISTROS, parse_distro_list
from untitled3000.services.wsl import find_wsl

_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)

#: git inside the test distribution without the user's global / system config
ISOLATED = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


@functools.cache
def distro_with_git() -> str | None:
    """A running distribution with git (None: no WSL, none running, or no git)."""
    exe = find_wsl()
    if exe is None:
        return None
    try:
        out = subprocess.run(
            [exe, "-l", "--running", "-q"], capture_output=True, timeout=10, creationflags=_FLAGS
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    for name in parse_distro_list(out.stdout):
        if name.casefold() in INTERNAL_DISTROS:
            continue
        try:
            probe = subprocess.run(
                [exe, "-d", name, "--cd", "/", "--exec", "git", "--version"],
                capture_output=True,
                timeout=30,
                creationflags=_FLAGS,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if probe.returncode == 0 and probe.stdout.startswith(b"git version"):
            return name
    return None


def need_distro() -> str:
    name = distro_with_git()
    if name is None:
        pytest.skip("no running WSL distribution with git")
    return name


def sh(
    distro: str, script: str, *args: str, input: bytes | None = None, check: bool = True
) -> subprocess.CompletedProcess[bytes]:
    """``sh -c script sh args…`` inside ``distro`` (isolated git config exported)."""
    exe = find_wsl()
    assert exe is not None
    env = [f"{k}={v}" for k, v in ISOLATED.items()]
    p = subprocess.run(
        [exe, "-d", distro, "--cd", "/", "--exec", "env", *env, "sh", "-c", script, "sh", *args],
        input=input,
        capture_output=True,
        timeout=120,
        creationflags=_FLAGS,
    )
    if check and p.returncode != 0:
        raise AssertionError(
            f"wsl sh failed ({p.returncode}): {script}\n{p.stderr.decode(errors='replace')}"
        )
    return p


@dataclass(frozen=True)
class WslDir:
    distro: str
    linux: str  # /tmp/u3k-test-…

    @property
    def unc(self) -> Path:
        return wsl_path(self.distro, self.linux)

    def path(self, rel: str = "") -> Path:
        return wsl_path(self.distro, f"{self.linux}/{rel}" if rel else self.linux)

    def sh(self, script: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        """``script`` run in this directory (``$D`` = its path; ``$1``… = ``args``)."""
        return sh(
            self.distro, f'D="$1"; shift; cd "$D" && {script}', self.linux, *args, check=check
        )


@contextmanager
def temp_dir(distro: str) -> Iterator[WslDir]:
    linux = f"/tmp/u3k-test-{secrets.token_hex(6)}"
    sh(distro, 'mkdir -p "$1"', linux)
    d = WslDir(distro, linux)
    try:
        yield d
    finally:
        sh(distro, 'rm -rf "$1"', linux, check=False)


def pgrep(distro: str, pattern: str) -> str:
    """Processes whose command line contains ``pattern`` (the grep itself excluded)."""
    p = sh(
        distro,
        'ps -eo pid,args | grep -F -- "$1" | grep -v -e "ps -eo" -e "grep -F"',
        pattern,
        check=False,
    )
    return p.stdout.decode(errors="replace").strip()
