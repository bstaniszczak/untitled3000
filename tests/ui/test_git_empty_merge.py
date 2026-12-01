"""GIT.2 (last clause): a merge whose result has no changes (the other branch's changes are
already applied) is concluded by Commit: no "Nothing is staged" refusal, MERGE_HEAD is gone."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.ui.conftest import pump
from tests.ui.test_git_ui import (  # noqa: F401  (fixtures + helpers)
    _git_isolation,
    open_doc,
    repo,
    sh,
    show_pane,
    wait_status,
    write,
)


def _empty_merge(repo: Path) -> None:  # noqa: F811  (the fixture imported above)
    """``main`` has the very change ``feature`` made: ``merge --no-commit`` stages nothing."""
    sh(repo, "checkout", "-q", "-b", "feature")
    write(repo / "a.txt", "shared change\n")
    sh(repo, "commit", "-q", "-am", "feature change")
    sh(repo, "checkout", "-q", "main")
    write(repo / "a.txt", "shared change\n")
    sh(repo, "commit", "-q", "-am", "same change on main")
    sh(repo, "merge", "-q", "--no-commit", "--no-ff", "feature")


def test_commit_concludes_a_merge_without_changes(u3k: Any, repo: Path) -> None:  # noqa: F811
    _empty_merge(repo)
    git_dir = repo / ".git"
    assert (git_dir / "MERGE_HEAD").exists()
    assert sh(repo, "diff", "--cached", "--name-only") == ""  # nothing staged
    open_doc(u3k, repo / "a.txt")
    st = wait_status(u3k, repo, lambda s: not s.staged)
    assert pump(lambda: st.merge is not None and st.merge.operation == "merge")
    pane = show_pane(u3k, repo)
    pane.message.SetValue("Merge feature")
    pane.commit()
    assert pump(lambda: not (git_dir / "MERGE_HEAD").exists(), timeout=10)
    assert "Nothing is staged" not in pane.output.GetValue()
    assert not pane.output.IsShown()
    assert sh(repo, "log", "-1", "--format=%s").strip() == "Merge feature"
    assert len(sh(repo, "log", "-1", "--format=%P").split()) == 2  # a real merge commit
    assert pump(lambda: st.merge is None or not st.merge.in_progress)
