"""Read-only checks against the real ``gh`` — opt-in: set ``U3K_TEST_REAL_FORGE=1`` (they
use the developer's own GitHub login; skipped without gh or a login).

Nothing here writes: auth status, the viewer, and listing pull requests of the user's
repository (which may have none). Deselect with ``-m "not forge_integration"``.
"""

from __future__ import annotations

import os
import shutil
from typing import Any, cast

import pytest
from forge_helpers import run

from untitled3000.services.forge import ForgeCli, GitHubRepo, RepoRef

pytestmark = pytest.mark.forge_integration

REPO = RepoRef("github", "github.com", "mstaniszczak/untitled3000", "origin", "")


@pytest.fixture(scope="module")
def real_gh() -> ForgeCli:
    if os.environ.get("U3K_TEST_REAL_FORGE") != "1":
        pytest.skip("set U3K_TEST_REAL_FORGE=1 to read from your real GitHub login")
    if shutil.which("gh") is None:
        pytest.skip("gh not installed")
    cli = ForgeCli("gh")
    st = run(cli.auth_status("github.com"))
    if not st.logged_in:
        pytest.skip("gh is not logged in to github.com")
    return cli


def test_real_auth_status(real_gh: ForgeCli) -> None:
    st = run(real_gh.auth_status("github.com"))
    assert st.logged_in and st.user and st.tool == "gh" and st.host == "github.com"
    assert "repo" in st.scopes  # the PR features need it
    rec = real_gh.log.entries()[-1]
    assert rec.command_line == "gh auth status --hostname github.com --json hosts"
    assert "gho_" not in rec.stderr_tail  # never a token in the log


def test_real_list_pull_requests(real_gh: ForgeCli) -> None:
    repo = GitHubRepo(real_gh, REPO, cast(Any, None))
    assert run(repo.viewer())
    page = run(repo.list_change_requests("all", limit=5))
    assert len(page.items) <= 5
    for cr in page.items:
        assert cr.provider == "github" and cr.number > 0 and cr.url.startswith("https://")
    mine = run(repo.list_change_requests("mine", limit=5))
    assert mine.total is not None
    assert run(repo.default_branch()) == "main"
