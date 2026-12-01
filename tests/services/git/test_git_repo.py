"""GitRepo against real temporary repositories."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from pathlib import Path

import pytest
from git_helpers import TEXT_V1, commit_all, run, sh, write

from untitled3000.services.git import GitError, GitRepo, GitRunner, NotARepository, discover

# ------------------------------------------------------------------------- discovery


def test_discover_from_file_dir_and_missing_path(repo_path: Path, runner: GitRunner) -> None:
    sub = repo_path / "dir with space"
    for p in (repo_path, sub, sub / "zażółć.txt", sub / "not" / "there.txt"):
        found = run(discover(p, runner))
        assert found is not None
        root, git_dir, common = found
        assert os.path.samefile(root, repo_path)
        assert os.path.samefile(git_dir, repo_path / ".git")
        assert os.path.samefile(common, repo_path / ".git")


def test_discover_outside_repo(tmp_path: Path, runner: GitRunner) -> None:
    outside = tmp_path / "plain"
    outside.mkdir()
    # tmp_path itself is not inside a repository (pytest's basetemp)
    assert run(discover(outside, runner)) is None
    with pytest.raises(NotARepository):
        run(GitRepo.open(outside, runner))


def test_linked_worktree(repo_path: Path, runner: GitRunner, tmp_path: Path) -> None:
    wt = tmp_path / "linked wt"
    sh(repo_path, "worktree", "add", "-q", "-b", "feature", str(wt))
    repo = run(GitRepo.open(wt / "a.txt", runner))
    assert os.path.samefile(repo.root, wt)
    assert repo.is_linked_worktree
    assert os.path.samefile(repo.common_dir, repo_path / ".git")
    st = run(repo.status())
    assert st.branch.head == "feature"
    watch = repo.watch()
    assert repo.git_dir / "index" in watch.files
    assert repo.common_dir / "refs" in watch.dirs
    assert repo.is_state_path(repo.git_dir / "HEAD")
    assert repo.is_state_path(repo.common_dir / "refs" / "heads" / "x")
    assert not repo.is_state_path(repo.git_dir / "index.lock")
    assert not repo.is_state_path(repo.common_dir / "objects" / "ab" / "cdef")
    assert not repo.is_state_path(wt / "a.txt")
    main = GitRepo(runner, repo_path, repo_path / ".git", repo_path / ".git")
    assert not main.is_linked_worktree
    # another worktree's index is not our state
    assert not main.is_state_path(repo.git_dir / "index")


def test_relpath(repo: GitRepo) -> None:
    assert repo.relpath(repo.root / "dir with space" / "zażółć.txt") == "dir with space/zażółć.txt"
    assert repo.relpath("dir with space/x") == "dir with space/x"
    assert repo.relpath(repo.root) == "."
    if os.name == "nt":
        assert repo.relpath(str(repo.root / "A.TXT").upper()) == "A.TXT"
        assert repo.relpath("sub\\file.txt") == "sub/file.txt"
    with pytest.raises(ValueError):
        repo.relpath(repo.root.parent / "elsewhere.txt")


# ------------------------------------------------------------------------- status


def test_status_clean_and_branch(repo: GitRepo) -> None:
    st = run(repo.status())
    assert st.clean
    assert st.branch.head == "main"
    assert st.branch.oid is not None and len(st.branch.oid) >= 40
    assert st.branch.upstream is None and st.branch.ahead is None
    assert not st.branch.detached and not st.branch.initial


def test_status_entries(repo: GitRepo, repo_path: Path) -> None:
    write(repo_path / "a.txt", "changed\n")
    sh(repo_path, "add", "a.txt")
    write(repo_path / "a.txt", "changed again\n")
    (repo_path / "gone.txt").unlink()
    write(repo_path / "dir with space" / "nowy plik ł.txt", "new\n")
    write(repo_path / "crlf.txt", b"one\r\nTWO\r\nthree\r\n")
    sh(repo_path, "mv", "bin.dat", "moved bin.dat")
    st = run(repo.status())
    a = st.get("a.txt")
    assert a is not None and (a.index, a.worktree) == ("M", "M") and a.staged and a.unstaged
    gone = st.get("gone.txt")
    assert gone is not None and gone.worktree == "D" and not gone.staged
    new = st.get("dir with space/nowy plik ł.txt")
    assert new is not None and new.kind == "untracked" and new.unstaged
    moved = st.get("moved bin.dat")
    assert moved is not None and moved.kind == "renamed"
    assert moved.orig_path == "bin.dat" and moved.score == 100
    assert moved.index == "R"
    crlf = st.get("crlf.txt")
    assert crlf is not None and crlf.worktree == "M"
    assert {e.path for e in st.untracked} == {"dir with space/nowy plik ł.txt"}
    # restricted to paths
    only = run(repo.status(["a.txt", repo_path / "gone.txt"]))
    assert {e.path for e in only.entries} == {"a.txt", "gone.txt"}


def test_status_ignored_optional(repo: GitRepo, repo_path: Path) -> None:
    write(repo_path / ".gitignore", "*.log\n")
    write(repo_path / "x.log", "log\n")
    assert run(repo.status()).get("x.log") is None
    st = run(repo.status(ignored=True))
    e = st.get("x.log")
    assert e is not None and e.kind == "ignored" and not e.unstaged
    assert not run(repo.status(untracked=False)).untracked


def test_status_initial_commit(make_repo: Callable[[str], Path], runner: GitRunner) -> None:
    root = make_repo("fresh")
    write(root / "f.txt", "x\n")
    repo = run(GitRepo.open(root, runner))
    st = run(repo.status())
    assert st.branch.initial and st.branch.head == "main"
    assert [e.kind for e in st.entries] == ["untracked"]
    run(repo.stage())
    st = run(repo.status())
    assert st.get("f.txt") is not None and st.get("f.txt").index == "A"  # type: ignore[union-attr]
    # unstage before the first commit
    run(repo.unstage(["f.txt"]))
    assert run(repo.status()).get("f.txt").kind == "untracked"  # type: ignore[union-attr]
    assert run(repo.head_message()) is None
    assert run(repo.head_oid()) is None
    assert run(repo.log()) == []
    assert run(repo.blame("f.txt")) == []
    # diff --cached before the first commit
    run(repo.stage("f.txt"))
    (fd,) = run(repo.diff(staged=True))
    assert fd.status == "added" and fd.new_path == "f.txt"
    oid = run(repo.commit("initial"))
    assert len(oid) >= 40
    assert run(repo.head_message()) == "initial"


def test_detached_head(repo: GitRepo, repo_path: Path) -> None:
    run(repo.checkout("HEAD~1", detach=True))
    st = run(repo.status())
    assert st.branch.detached and st.branch.head is None
    assert not any(b.current for b in run(repo.branches()))


# ------------------------------------------------------------------------- content


def test_show_head_index_missing(repo: GitRepo, repo_path: Path) -> None:
    assert run(repo.show("HEAD", "a.txt")) == TEXT_V1.replace("line 5\n", "line five\n").encode()
    assert run(repo.show("HEAD~1", "a.txt")) == TEXT_V1.encode()
    write(repo_path / "a.txt", "staged\n")
    sh(repo_path, "add", "a.txt")
    assert run(repo.show("", repo_path / "a.txt")) == b"staged\n"
    assert run(repo.show("HEAD", "nope.txt")) is None
    assert run(repo.show("", "nope.txt")) is None
    assert run(repo.show("HEAD", "dir with space/zażółć.txt")) == "gęślą\njaźń\n".encode()
    assert run(repo.show("HEAD", "crlf.txt")) == b"one\r\ntwo\r\nthree\r\n"
    assert run(repo.show("HEAD", "bin.dat")) == bytes(range(256))


def test_show_with_filters(make_repo: Callable[[str], Path], runner: GitRunner) -> None:
    root = make_repo("eol")
    write(root / ".gitattributes", "*.txt text eol=crlf\n")
    write(root / "w.txt", b"a\r\nb\r\n")
    commit_all(root, "eol")
    repo = GitRepo(runner, root, root / ".git", root / ".git")
    assert run(repo.show("HEAD", "w.txt")) == b"a\nb\n"  # normalised in the repository
    assert run(repo.show("HEAD", "w.txt", filters=True)) == b"a\r\nb\r\n"


def test_diff_unstaged_and_staged(repo: GitRepo, repo_path: Path) -> None:
    write(repo_path / "a.txt", TEXT_V1.replace("line 2\n", "line two\n"))
    write(repo_path / "crlf.txt", b"one\r\nTWO\r\nthree")
    write(repo_path / "bin.dat", bytes(range(255, -1, -1)))
    files = {fd.path: fd for fd in run(repo.diff())}
    assert set(files) == {"a.txt", "crlf.txt", "bin.dat"}
    assert files["bin.dat"].binary and not files["bin.dat"].hunks
    crlf = files["crlf.txt"]
    kinds = [(ln.kind, ln.content, ln.no_newline) for ln in crlf.hunks[0].lines]
    assert ("-", b"two\r", False) in kinds
    assert ("+", b"three", True) in kinds  # last line without newline, \r kept elsewhere
    a = files["a.txt"]
    assert a.status == "modified" and a.old_mode == "100644"
    assert len(a.hunks) == 1  # lines 2 and 5 are within 2 x 3 context lines: one hunk
    assert run(repo.diff(staged=True)) == []
    sh(repo_path, "add", "a.txt")
    (staged,) = run(repo.diff("a.txt", staged=True))
    assert staged.path == "a.txt"
    assert run(repo.diff("a.txt")) == []
    # against a revision
    vs_first = run(repo.diff("a.txt", rev="HEAD~1", staged=True))
    assert len(vs_first) == 1


def test_diff_context_and_renames(repo: GitRepo, repo_path: Path) -> None:
    sh(repo_path, "mv", "gone.txt", "renamed.txt")
    no_ren = run(repo.diff(staged=True))
    assert {fd.status for fd in no_ren} == {"added", "deleted"}
    ren = run(repo.diff(staged=True, renames=True))
    assert [(fd.status, fd.old_path, fd.new_path) for fd in ren] == [
        ("renamed", "gone.txt", "renamed.txt")
    ]
    head = TEXT_V1.replace("line 5\n", "line five\n")
    write(repo_path / "a.txt", head.replace("line 10\n", "x\n"))
    (fd,) = run(repo.diff("a.txt", context=0))
    assert [(ln.kind, ln.content) for ln in fd.hunks[0].lines] == [("-", b"line 10"), ("+", b"x")]
    (fd,) = run(repo.diff("a.txt", context=1))
    assert [ln.kind for ln in fd.hunks[0].lines] == [" ", "-", "+", " "]


# ------------------------------------------------------------------------- staging


def test_stage_unstage_discard_files(repo: GitRepo, repo_path: Path) -> None:
    write(repo_path / "a.txt", "new content\n")
    (repo_path / "gone.txt").unlink()
    write(repo_path / "dir with space" / "new ł.txt", "n\n")
    run(repo.stage([repo_path / "a.txt", "gone.txt", "dir with space/new ł.txt"]))
    st = run(repo.status())
    assert {e.path: e.index for e in st.staged} == {
        "a.txt": "M",
        "gone.txt": "D",
        "dir with space/new ł.txt": "A",
    }
    run(repo.unstage(["a.txt", "gone.txt"]))
    st = run(repo.status())
    assert {e.path for e in st.staged} == {"dir with space/new ł.txt"}
    run(repo.discard(["a.txt", "gone.txt"]))
    assert (repo_path / "a.txt").read_bytes() == TEXT_V1.replace("line 5\n", "line five\n").encode()
    assert (repo_path / "gone.txt").exists()
    # untracked files need the explicit flag
    write(repo_path / "junk.txt", "junk\n")
    with pytest.raises(ValueError, match=r"junk\.txt"):
        run(repo.discard(["junk.txt"]))
    assert (repo_path / "junk.txt").exists()
    run(repo.discard(["junk.txt"], untracked=True))
    assert not (repo_path / "junk.txt").exists()


def test_stage_literal_pathspec(repo: GitRepo, repo_path: Path) -> None:
    write(repo_path / "we[ir]d.txt", "a\n")
    write(repo_path / "wid.txt", "b\n")  # would match the glob "we[ir]d.txt"? no: "wid" ≠ "we?d"
    write(repo_path / "wed.txt", "c\n")
    run(repo.stage(["we[ir]d.txt"]))
    assert {e.path for e in run(repo.status()).staged} == {"we[ir]d.txt"}


def test_stage_all_and_discard_all(repo: GitRepo, repo_path: Path) -> None:
    write(repo_path / "a.txt", "x\n")
    write(repo_path / "u.txt", "u\n")
    run(repo.stage())
    assert {e.path for e in run(repo.status()).staged} == {"a.txt", "u.txt"}
    run(repo.unstage())
    assert not run(repo.status()).staged
    run(repo.discard())
    st = run(repo.status())
    assert [e.path for e in st.entries] == ["u.txt"]
    run(repo.discard(untracked=True))
    assert run(repo.status()).clean


def test_stage_hunks_and_lines(repo: GitRepo, repo_path: Path) -> None:
    base = TEXT_V1.replace("line 5\n", "line five\n")
    lines = base.splitlines(keepends=True)
    lines[1] = "CHANGED 2\n"
    lines[15] = "CHANGED 16\n"
    lines.insert(16, "INSERTED\n")
    write(repo_path / "a.txt", "".join(lines))
    (fd,) = run(repo.diff("a.txt"))
    assert len(fd.hunks) == 2
    assert run(repo.stage_hunk(fd, 1))
    (staged,) = run(repo.diff("a.txt", staged=True))
    assert len(staged.hunks) == 1 and b"CHANGED 16" in b"".join(
        ln.content for ln in staged.hunks[0].lines
    )
    run(repo.unstage_hunk(staged, 0))
    assert run(repo.diff(staged=True)) == []
    # stage only the "+INSERTED" line of the second hunk
    (fd,) = run(repo.diff("a.txt"))
    h = fd.hunks[1]
    idx = [i for i, ln in enumerate(h.lines) if ln.content == b"INSERTED"]
    assert run(repo.stage_lines(fd, 1, idx))
    index_text = run(repo.show("", "a.txt"))
    assert index_text is not None
    expected = base.replace("line 16\n", "line 16\nINSERTED\n")
    assert index_text.decode() == expected
    # discard the first hunk in the worktree
    (fd,) = run(repo.diff("a.txt"))
    first = next(
        i
        for i, hk in enumerate(fd.hunks)
        if b"CHANGED 2" in b"".join(ln.content for ln in hk.lines)
    )
    assert run(repo.discard_hunk(fd, first))
    text = (repo_path / "a.txt").read_text()
    assert "CHANGED 2" not in text and "CHANGED 16" in text
    # empty selection → nothing to do
    (fd,) = run(repo.diff("a.txt"))
    assert not run(repo.stage_lines(fd, 0, []))


def test_stage_lines_crlf_and_no_newline(repo: GitRepo, repo_path: Path) -> None:
    write(repo_path / "crlf.txt", b"one\r\nTWO\r\nthree\r\nfour")
    (fd,) = run(repo.diff("crlf.txt"))
    h = fd.hunks[0]
    plus_four = [i for i, ln in enumerate(h.lines) if ln.kind == "+" and ln.content == b"four"]
    assert run(repo.stage_lines(fd, 0, plus_four))
    # the index got "four" appended (and three's line break is intact)
    assert run(repo.show("", "crlf.txt")) == b"one\r\ntwo\r\nthree\r\nfour"
    (fd,) = run(repo.diff("crlf.txt"))
    assert run(repo.stage_hunk(fd, 0))
    assert run(repo.show("", "crlf.txt")) == b"one\r\nTWO\r\nthree\r\nfour"


def test_partial_stage_of_new_and_deleted_files(repo: GitRepo, repo_path: Path) -> None:
    # new file: git add -N, then stage one line
    write(repo_path / "nowy.txt", "first\nsecond\n")
    run(repo.git("add", "-N", "nowy.txt", write=True))
    (fd,) = run(repo.diff("nowy.txt"))
    assert fd.status == "added"
    assert run(repo.stage_lines(fd, 0, [1]))
    assert run(repo.show("", "nowy.txt")) == b"second\n"
    # unstaging every line of an added file removes it from the index (untracked again)
    (st,) = run(repo.diff("nowy.txt", staged=True))
    assert run(repo.unstage_lines(st, 0, [0]))
    assert run(repo.show("", "nowy.txt")) is None
    assert run(repo.status()).get("nowy.txt").kind == "untracked"  # type: ignore[union-attr]
    # deleted file: stage the removal of one line only
    (repo_path / "dir with space" / "zażółć.txt").unlink()
    (fd,) = run(repo.diff("dir with space/zażółć.txt"))
    assert fd.status == "deleted"
    assert run(repo.stage_lines(fd, 0, [0]))
    assert run(repo.show("", "dir with space/zażółć.txt")) == "jaźń\n".encode()
    # whole hunk of the rest → the file is deleted in the index
    (fd,) = run(repo.diff("dir with space/zażółć.txt"))
    assert run(repo.stage_hunk(fd, 0))
    assert run(repo.show("", "dir with space/zażółć.txt")) is None
    # unstage part of the staged deletion → the file comes back with that line
    (st,) = run(repo.diff("dir with space/zażółć.txt", staged=True))
    assert st.status == "deleted"
    assert run(repo.unstage_lines(st, 0, [1]))
    assert run(repo.show("", "dir with space/zażółć.txt")) == "jaźń\n".encode()


def test_apply_errors_and_check(repo: GitRepo, repo_path: Path) -> None:
    write(repo_path / "a.txt", "totally different\n")
    (fd,) = run(repo.diff("a.txt"))
    write(repo_path / "a.txt", TEXT_V1)  # the diff is stale now — but staging uses the index
    sh(repo_path, "add", "a.txt")  # index changed: the patch no longer applies
    from untitled3000.core.gitdiff import hunk_patch

    patch = hunk_patch(fd, 0)
    assert patch is not None
    with pytest.raises(GitError) as ei:
        run(repo.apply(patch, cached=True, check=True))
    assert "patch does not apply" in str(ei.value) or "patch failed" in str(ei.value)


# ------------------------------------------------------------------------- commits


def test_commit_amend_message_and_hooks(repo: GitRepo, repo_path: Path) -> None:
    write(repo_path / "a.txt", "commit me\n")
    run(repo.stage("a.txt"))
    msg = 'Zażółć gęślą jaźń\n\nTreść "cytat" i $HOME `x`\n'
    oid = run(repo.commit(msg))
    assert oid == sh(repo_path, "rev-parse", "HEAD").decode().strip()
    assert run(repo.head_message()) == msg.rstrip("\n")
    # amend keeps the message with None, replaces it otherwise
    write(repo_path / "a.txt", "amended\n")
    run(repo.stage("a.txt"))
    oid2 = run(repo.commit(None, amend=True))
    assert oid2 != oid and run(repo.head_message()) == msg.rstrip("\n")
    run(repo.commit("new subject", amend=True, signoff=True))
    assert run(repo.head_message()).startswith("new subject\n\nSigned-off-by: Test User")  # type: ignore[union-attr]
    with pytest.raises(ValueError):
        run(repo.commit(None))
    # nothing to commit
    with pytest.raises(GitError):
        run(repo.commit("empty"))
    run(repo.commit("empty", allow_empty=True))
    # a failing pre-commit hook: its output is in the error
    hooks = repo_path / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    write(hooks / "pre-commit", "#!/bin/sh\necho 'lint failed: bad style' >&2\nexit 1\n")
    os.chmod(hooks / "pre-commit", 0o755)
    write(repo_path / "a.txt", "hooked\n")
    run(repo.stage("a.txt"))
    with pytest.raises(GitError) as ei:
        run(repo.commit("blocked"))
    assert "lint failed: bad style" in str(ei.value)
    assert ei.value.command.startswith("git commit")


# ------------------------------------------------------------------------- blame


def test_blame_committed_and_unsaved(repo: GitRepo, repo_path: Path) -> None:
    lines = run(repo.blame("a.txt"))
    assert [b.line for b in lines] == list(range(20))
    assert lines[4].commit.summary == "second" and lines[0].commit.summary == "first"
    assert lines[0].commit.author == "Test User"
    assert lines[0].commit.author_mail == "<test@example.com>"
    assert lines[0].commit.author_time > 0 and lines[0].commit.author_tz
    assert lines[4].commit.previous_oid == lines[0].oid
    assert lines[4].commit.previous_path == "a.txt"
    assert lines[0].commit.boundary
    assert lines[0].filename == "a.txt" and lines[19].filename == "a.txt"
    assert lines[0].commit is lines[1].commit  # shared commit objects
    # unsaved buffer: an inserted line is "not committed yet"
    text = TEXT_V1.replace("line 5\n", "line five\n").replace("line 3\n", "line 3\nNEW\n")
    lines = run(repo.blame(repo_path / "a.txt", contents=text.encode()))
    assert len(lines) == 21
    assert lines[3].uncommitted and not lines[2].uncommitted and not lines[4].uncommitted
    # at an older revision
    old = run(repo.blame("a.txt", rev="HEAD~1"))
    assert {b.commit.summary for b in old} == {"first"}
    # CRLF and Polish path
    pl = run(repo.blame("dir with space/zażółć.txt"))
    assert len(pl) == 2 and pl[0].filename == "dir with space/zażółć.txt"
    assert len(run(repo.blame("crlf.txt"))) == 3
    assert run(repo.blame("untracked-file.txt")) == []


def test_blame_of_a_line_range(repo: GitRepo, repo_path: Path) -> None:
    """``lines`` blames only part of the file (W-17: the inline blame of a long file after
    every typing pause); same answers as the whole-file blame for those lines."""
    whole = run(repo.blame("a.txt"))
    part = run(repo.blame("a.txt", lines=(3, 5)))
    assert [b.line for b in part] == [3, 4, 5]
    assert [(b.oid, b.orig_line) for b in part] == [(b.oid, b.orig_line) for b in whole[3:6]]
    text = TEXT_V1.replace("line 3\n", "line 3\nNEW\n")
    part = run(repo.blame("a.txt", contents=text.encode(), lines=(3, 3)))
    assert [(b.line, b.uncommitted) for b in part] == [(3, True)]
    with pytest.raises(ValueError):
        run(repo.blame("a.txt", lines=(5, 4)))


def test_blame_after_rename(repo: GitRepo, repo_path: Path) -> None:
    sh(repo_path, "mv", "gone.txt", "kept.txt")
    commit_all(repo_path, "rename")
    (line,) = run(repo.blame("kept.txt"))
    assert line.filename == "gone.txt" and line.commit.summary == "first"


# ------------------------------------------------------------------------- log


def test_log(repo: GitRepo, repo_path: Path) -> None:
    commits = run(repo.log())
    assert [c.subject for c in commits] == ["second", "first"]
    assert commits[0].parents == (commits[1].oid,) and commits[1].parents == ()
    assert commits[0].author_name == "Test User" and commits[0].author_time > 0
    assert commits[0].short_oid == commits[0].oid[:7]
    assert [c.subject for c in run(repo.log(limit=1, skip=1))] == ["first"]
    assert [c.subject for c in run(repo.log("gone.txt"))] == ["first"]
    sh(repo_path, "mv", "gone.txt", "kept.txt")
    commit_all(repo_path, "rename it")
    assert [c.subject for c in run(repo.log("kept.txt", follow=True))] == ["rename it", "first"]
    assert run(repo.log(rev="no-such-branch")) == []


# ------------------------------------------------------------------------- branches


def test_branches_create_checkout_rename_delete(repo: GitRepo, repo_path: Path) -> None:
    run(repo.create_branch("feature/x"))
    assert run(repo.status()).branch.head == "feature/x"
    run(repo.create_branch("other", "HEAD~1", checkout=False))
    by_name = {b.name: b for b in run(repo.branches())}
    assert set(by_name) == {"main", "feature/x", "other"}
    assert by_name["feature/x"].current and not by_name["main"].current
    assert by_name["other"].subject == "first" and by_name["main"].subject == "second"
    assert by_name["main"].author == "Test User" and by_name["main"].date > 0
    assert by_name["main"].ref == "refs/heads/main" and not by_name["main"].is_remote
    run(repo.checkout("main"))
    run(repo.rename_branch("other", "renamed"))
    run(repo.delete_branch("feature/x"))  # same commit as main: merged
    run(repo.create_branch("unmerged"))
    run(repo.git("commit", "-q", "--allow-empty", "-m", "only here", write=True))
    run(repo.checkout("main"))
    with pytest.raises(GitError, match="not fully merged"):
        run(repo.delete_branch("unmerged"))
    run(repo.delete_branch("unmerged", force=True))
    assert {b.name for b in run(repo.branches())} == {"main", "renamed"}


def test_checkout_conflicting_changes_raise(repo: GitRepo, repo_path: Path) -> None:
    run(repo.create_branch("older", "HEAD~1", checkout=False))
    write(repo_path / "a.txt", "local edit\n")
    with pytest.raises(GitError) as ei:
        run(repo.checkout("older"))
    assert "overwritten" in str(ei.value)


# ------------------------------------------------------------------------- merge state / conflicts


def _make_conflict(repo_path: Path) -> None:
    sh(repo_path, "switch", "-q", "-c", "theirs")
    write(repo_path / "a.txt", TEXT_V1.replace("line 10\n", "line 10 theirs\n"))
    commit_all(repo_path, "theirs")
    sh(repo_path, "switch", "-q", "main")
    write(repo_path / "a.txt", TEXT_V1.replace("line 10\n", "line 10 ours\n"))
    commit_all(repo_path, "ours")
    sh(repo_path, "merge", "-q", "theirs", check=False)


def test_merge_state_and_conflicts(repo: GitRepo, repo_path: Path) -> None:
    assert not run(repo.merge_state()).in_progress
    _make_conflict(repo_path)
    ms = run(repo.merge_state())
    assert ms.operation == "merge" and ms.conflicted == ("a.txt",)
    st = run(repo.status())
    (e,) = st.conflicted
    assert e.path == "a.txt" and e.conflict == "both_modified"
    assert not e.staged and not e.unstaged
    ours = run(repo.show(":2", "a.txt"))
    theirs = run(repo.show(":3", "a.txt"))
    assert ours is not None and b"line 10 ours" in ours
    assert theirs is not None and b"line 10 theirs" in theirs
    assert run(repo.show("", "a.txt")) is None  # no stage 0 while conflicted

    from untitled3000.core.conflicts import find_conflicts, resolve

    text = (repo_path / "a.txt").read_text()
    (c,) = find_conflicts(text)
    write(repo_path / "a.txt", resolve(text, c, "theirs"))
    run(repo.stage("a.txt"))
    assert run(repo.merge_state()).conflicted == ()
    run(repo.commit("merge"))
    assert not run(repo.merge_state()).in_progress


def test_rebase_state(repo: GitRepo, repo_path: Path) -> None:
    sh(repo_path, "switch", "-q", "-c", "topic", "HEAD~1")
    write(repo_path / "a.txt", TEXT_V1.replace("line 5\n", "line FIVE topic\n"))
    commit_all(repo_path, "topic change")
    sh(repo_path, "rebase", "main", check=False)
    ms = run(repo.merge_state())
    assert ms.operation == "rebase"
    assert ms.head_name == "refs/heads/topic"
    assert ms.conflicted == ("a.txt",)
    assert ms.step == 1 and ms.total == 1
    sh(repo_path, "rebase", "--abort")
    assert run(repo.merge_state()).operation is None


def test_whole_sections_of_thousands_of_paths(repo: GitRepo, repo_path: Path) -> None:
    # One command line for every path exceeded Windows' 32 767 characters: nothing happened.
    from untitled3000.services.git import repo as repo_mod

    names = [f"many/{'long-name-' * 4}{i:04d}.txt" for i in range(900)]
    assert sum(len(n) + 12 for n in names) > 3 * repo_mod.ARGV_BUDGET
    for n in names:
        write(repo_path / n, "x\n")
    run(repo.stage(names))
    assert len(run(repo.status()).staged) == len(names)
    run(repo.unstage(names))
    assert not run(repo.status()).staged
    run(repo.stage(names[:450]))
    run(repo.git("commit", "-q", "-m", "half", write=True))
    for n in names[:450]:
        write(repo_path / n, "changed\n")
    run(repo.discard(names, untracked=True))  # 450 tracked (restored) + 450 untracked (deleted)
    st = run(repo.status())
    assert st.clean
    assert all((repo_path / n).read_text() == "x\n" for n in names[:450])
    assert not any((repo_path / n).exists() for n in names[450:])


def test_option_like_revisions_are_not_options(repo: GitRepo, repo_path: Path) -> None:
    # a revision / branch value starting with "-" must never reach git's option parser
    evil = "--output=" + str(repo_path / "pwned.txt")
    with contextlib.suppress(GitError):  # "must come before non-option arguments"
        assert run(repo.log(rev=evil)) == []
    with pytest.raises(GitError):
        run(repo.diff(rev=evil))
    with pytest.raises(GitError):
        run(repo.create_branch("x", evil))
    with pytest.raises(GitError):
        run(repo.checkout(evil))
    with pytest.raises(GitError):
        run(repo.delete_branch("--all"))
    assert run(repo.show(evil, "a.txt")) is None
    with pytest.raises(GitError):
        run(repo.blame("a.txt", rev=evil))
    assert not (repo_path / "pwned.txt").exists()
    assert {b.name for b in run(repo.branches())} == {"main"}


def test_diff_is_current_detects_a_changed_file(repo: GitRepo, repo_path: Path) -> None:
    # the Changes pane keeps expanded diffs until the status changes; a hunk shown before
    # a further edit of the (still modified) file must not be staged
    write(repo_path / "a.txt", "changed once\n" + TEXT_V1)
    (fd,) = run(repo.diff("a.txt"))
    assert run(repo.diff_is_current(fd))
    write(repo_path / "a.txt", "changed twice\n" + TEXT_V1)
    assert not run(repo.diff_is_current(fd))
    run(repo.stage(["a.txt"]))
    (staged,) = run(repo.diff("a.txt", staged=True))
    assert run(repo.diff_is_current(staged, staged=True))
    assert not run(repo.diff_is_current(staged))  # nothing unstaged left


def test_current_selection_follows_unchanged_hunks(repo: GitRepo, repo_path: Path) -> None:
    lines = TEXT_V1.replace("line 5\n", "line five\n").splitlines(keepends=True)
    two = list(lines)
    two[1] = "line TWO\n"
    two[-2] = "line END\n"
    write(repo_path / "a.txt", "".join(two))
    (fd,) = run(repo.diff("a.txt"))
    assert len(fd.hunks) == 2
    run(repo.stage_hunk(fd, 1))  # the shown diff is now stale: its hunk 1 is staged
    moved = run(repo.current_selection(fd, {0: None}))
    assert moved is not None and moved[1] == {0: None}
    assert run(repo.current_selection(fd, {1: None})) is None  # not unstaged any more
    write(repo_path / "a.txt", "".join(two).replace("line TWO", "line 2!"))
    assert run(repo.current_selection(fd, {0: None})) is None  # edited since shown
