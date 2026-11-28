"""fetch / pull / push against a bare repository in a temp dir (no network)."""

from __future__ import annotations

from pathlib import Path

import pytest
from git_helpers import commit_all, init_repo, run, sh, write

from untitled3000.services.git import GitError, GitRepo, GitRunner, Progress


@pytest.fixture
def remote_setup(repo_path: Path, tmp_path: Path, runner: GitRunner) -> tuple[GitRepo, Path, Path]:
    """``repo`` (with origin = a bare repo) and a second clone of the same remote."""
    bare = init_repo(tmp_path / "remote.git", bare=True)
    sh(repo_path, "remote", "add", "origin", str(bare))
    sh(repo_path, "push", "-q", "-u", "origin", "main")
    other = tmp_path / "other clone"
    sh(tmp_path, "clone", "-q", str(bare), str(other))
    for k, v in (("user.name", "Other"), ("user.email", "o@example.com")):
        sh(other, "config", k, v)
    repo = GitRepo(runner, repo_path, repo_path / ".git", repo_path / ".git")
    return repo, bare, other


def test_remotes_and_upstream(remote_setup: tuple[GitRepo, Path, Path]) -> None:
    repo, bare, _ = remote_setup
    (origin,) = run(repo.remotes())
    assert origin.name == "origin" and Path(origin.fetch_url) == bare
    st = run(repo.status())
    assert st.branch.upstream == "origin/main" and (st.branch.ahead, st.branch.behind) == (0, 0)
    by_name = {b.name: b for b in run(repo.branches())}
    assert by_name["main"].upstream == "origin/main"
    assert by_name["main"].ahead == 0 and by_name["main"].behind == 0
    remote_main = by_name["origin/main"]
    assert remote_main.is_remote and remote_main.remote == "origin"
    assert remote_main.ref == "refs/remotes/origin/main"


def test_fetch_pull_with_progress(remote_setup: tuple[GitRepo, Path, Path]) -> None:
    repo, _, other = remote_setup
    write(other / "a.txt", "from the other clone\n")
    commit_all(other, "other change")
    sh(other, "push", "-q")
    events: list[Progress] = []
    run(repo.fetch(progress=events.append))
    st = run(repo.status())
    assert st.branch.behind == 1 and st.branch.ahead == 0
    # local transports report at least some phases ("Unpacking objects" …) — not guaranteed
    # for tiny fetches, so only check the shape of what came
    for p in events:
        assert p.phase and (p.percent is None or 0 <= p.percent <= 100)
    run(repo.pull(ff_only=True))
    assert (repo.root / "a.txt").read_text() == "from the other clone\n"
    assert run(repo.status()).branch.behind == 0


def test_push_set_upstream_and_rejection(remote_setup: tuple[GitRepo, Path, Path]) -> None:
    repo, bare, other = remote_setup
    run(repo.create_branch("feature"))
    write(repo.root / "f.txt", "feature\n")
    run(repo.stage("f.txt"))
    run(repo.commit("feature commit"))
    result = run(repo.push(branch="feature", set_upstream=True))
    assert Path(result.url) == bare
    (ref,) = result.refs
    assert ref.flag == "*" and ref.remote_ref == "refs/heads/feature" and not ref.rejected
    assert run(repo.status()).branch.upstream == "origin/feature"
    # rejected non-fast-forward push
    run(repo.checkout("main"))
    write(other / "a.txt", "conflicting remote change\n")
    commit_all(other, "remote ahead")
    sh(other, "push", "-q")
    write(repo.root / "a.txt", "local change\n")
    run(repo.stage("a.txt"))
    run(repo.commit("local ahead"))
    with pytest.raises(GitError) as ei:
        run(repo.push())
    assert "rejected" in str(ei.value)
    # pull with rebase=False and diverged history: a merge (no editor is opened)
    run(repo.fetch())
    with pytest.raises(GitError):
        run(repo.pull(rebase=False))  # conflicting a.txt → merge conflict
    assert run(repo.merge_state()).operation == "merge"


def test_pull_rebase_and_force_with_lease(remote_setup: tuple[GitRepo, Path, Path]) -> None:
    repo, _, other = remote_setup
    write(other / "remote.txt", "r\n")
    commit_all(other, "remote file")
    sh(other, "push", "-q")
    write(repo.root / "local.txt", "l\n")
    run(repo.stage("local.txt"))
    run(repo.commit("local file"))
    run(repo.pull(rebase=True))
    subjects = [c.subject for c in run(repo.log(limit=3))]
    assert subjects == ["local file", "remote file", "second"]
    run(repo.push())
    run(repo.commit("amended local file", amend=True))
    with pytest.raises(GitError):
        run(repo.push())  # non-fast-forward
    result = run(repo.push(force_with_lease=True))
    assert result.refs[0].flag == "+"


def test_fetch_unknown_remote_fails_fast(repo: GitRepo) -> None:
    with pytest.raises(GitError) as ei:
        run(repo.fetch("nowhere"))
    assert "nowhere" in str(ei.value)
