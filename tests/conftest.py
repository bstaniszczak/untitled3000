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
        "tests that build or start something use only a temp copy of "
        "tests/fixtures/docker_sample under a unique compose project name and remove it "
        "afterwards (down --rmi local -v) — nothing else is touched",
    )


_FORGE_TOKENS = (
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "GITLAB_TOKEN",
    "GLAB_TOKEN",
    "OAUTH_TOKEN",
)


@pytest.fixture(autouse=True)
def _no_real_forge_login(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Never the developer's GitHub / GitLab login in tests: a real gh / glab reached by
    mistake finds an empty config directory and no token (the fakes ignore all of this).
    Only the opt-in ``forge_integration`` tests (U3K_TEST_REAL_FORGE=1) keep the login."""
    if request.node.get_closest_marker("forge_integration") is not None:
        return
    home = tmp_path_factory.mktemp("forge-cli-home")
    monkeypatch.setenv("GH_CONFIG_DIR", str(home / "gh"))
    monkeypatch.setenv("GLAB_CONFIG_DIR", str(home / "glab"))
    for name in _FORGE_TOKENS:
        monkeypatch.delenv(name, raising=False)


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
