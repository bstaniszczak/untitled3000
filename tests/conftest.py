from __future__ import annotations

import glob
import os
import shutil

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "wsl_integration: runs programs inside a running WSL distribution "
        "(skipped without one; deselect with -m 'not wsl_integration')",
    )
    config.addinivalue_line(
        "markers",
        "docker_integration: talks to a real Docker engine (opt-in: set U3K_TEST_DOCKER=1); "
        "tests that build or start something use a temp copy of tests/fixtures/docker_sample "
        "under a unique compose project name and remove it (down --rmi local -v)",
    )


def find_rg() -> str | None:
    """ripgrep for tests: ``U3K_TEST_RG`` → PATH → a winget install (not always on PATH)."""
    env = os.environ.get("U3K_TEST_RG")
    if env:
        return env if os.path.isfile(env) else None
    found = shutil.which("rg")
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if local:
        pattern = os.path.join(
            local, "Microsoft", "WinGet", "Packages", "BurntSushi.ripgrep.MSVC_*", "*", "rg.exe"
        )
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]
    return None


@pytest.fixture(scope="session")
def rg_exe() -> str:
    rg = find_rg()
    if rg is None:
        pytest.skip("ripgrep (rg) not found")
    return rg
