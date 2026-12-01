"""Staging / discarding under line-ending conversion and non-UTF-8 files (real git)."""

from __future__ import annotations

from pathlib import Path

import pytest
from git_helpers import commit_all, init_repo, run, sh, write

from untitled3000.core.gitdiff import PatchMismatch
from untitled3000.services.git import GitRepo, GitRunner


def _repo(tmp_path: Path) -> tuple[Path, GitRepo]:
    root = init_repo(tmp_path / "repo")
    return root, GitRepo(GitRunner(), root, root / ".git", root / ".git")


def _crlf_setup(tmp_path: Path, autocrlf: str, base: bytes = b"a\nb\nc\n") -> tuple[Path, GitRepo]:
    """HEAD and the index hold the LF form; the caller writes a CRLF worktree file."""
    root, repo = _repo(tmp_path)
    write(root / "f.txt", base)
    commit_all(root, "base")
    sh(root, "config", "core.autocrlf", autocrlf)
    return root, repo


@pytest.mark.parametrize("autocrlf", ["input", "true"])
def test_discard_hunk_keeps_every_other_line_ending(tmp_path: Path, autocrlf: str) -> None:
    root, repo = _crlf_setup(tmp_path, autocrlf)
    write(root / "f.txt", b"a\r\nB\r\nc\r\n")
    (fd,) = run(repo.diff("f.txt"))
    assert run(repo.discard_hunk(fd, 0))
    assert (root / "f.txt").read_bytes() == b"a\r\nb\r\nc\r\n"


@pytest.mark.parametrize("autocrlf", ["input", "true"])
def test_discard_line_keeps_other_changes_and_endings(tmp_path: Path, autocrlf: str) -> None:
    base = b"".join(b"line %d\n" % i for i in range(1, 21))
    root, repo = _crlf_setup(tmp_path, autocrlf, base)
    changed = base.replace(b"line 2\n", b"TWO\n").replace(b"line 18\n", b"EIGHTEEN\nextra\n")
    write(root / "f.txt", changed.replace(b"\n", b"\r\n"))
    (fd,) = run(repo.diff("f.txt"))
    last = len(fd.hunks) - 1
    extra = [i for i, ln in enumerate(fd.hunks[last].lines) if ln.content == b"extra"]
    assert run(repo.discard_lines(fd, last, extra))
    expected = base.replace(b"line 2\n", b"TWO\n").replace(b"line 18\n", b"EIGHTEEN\n")
    assert (root / "f.txt").read_bytes() == expected.replace(b"\n", b"\r\n")
    # a removed line comes back with the file's ending
    (fd,) = run(repo.diff("f.txt"))
    assert run(repo.discard_hunk(fd, 0))
    data = (root / "f.txt").read_bytes()
    assert b"line 2\r\n" in data and b"TWO" not in data and b"EIGHTEEN\r\n" in data


def test_discard_with_eol_attribute(tmp_path: Path) -> None:
    root, repo = _repo(tmp_path)
    write(root / ".gitattributes", b"*.txt text eol=crlf\n")
    write(root / "f.txt", b"a\nb\nc\n")
    commit_all(root, "base")
    write(root / "f.txt", b"a\r\nB\r\nc\r\n")
    (fd,) = run(repo.diff("f.txt"))
    assert run(repo.discard_hunk(fd, 0))
    assert (root / "f.txt").read_bytes() == b"a\r\nb\r\nc\r\n"


def test_discard_stale_file_fails_and_leaves_it_alone(tmp_path: Path) -> None:
    root, repo = _crlf_setup(tmp_path, "input")
    write(root / "f.txt", b"a\r\nB\r\nc\r\n")
    (fd,) = run(repo.diff("f.txt"))
    edited = b"a\r\nsomething else\r\nc\r\n"
    write(root / "f.txt", edited)
    with pytest.raises(PatchMismatch):
        run(repo.discard_hunk(fd, 0))
    assert (root / "f.txt").read_bytes() == edited


def test_discard_after_lines_were_added_above_still_applies(tmp_path: Path) -> None:
    root, repo = _crlf_setup(tmp_path, "input")
    write(root / "f.txt", b"a\r\nB\r\nc\r\n")
    (fd,) = run(repo.diff("f.txt"))
    write(root / "f.txt", b"new\r\nnew2\r\na\r\nB\r\nc\r\n")
    assert run(repo.discard_hunk(fd, 0))
    assert (root / "f.txt").read_bytes() == b"new\r\nnew2\r\na\r\nb\r\nc\r\n"


def test_discard_last_line_without_newline_in_crlf_file(tmp_path: Path) -> None:
    root, repo = _crlf_setup(tmp_path, "input", b"a\nb\nc")
    write(root / "f.txt", b"a\r\nb\r\nC")
    (fd,) = run(repo.diff("f.txt"))
    assert run(repo.discard_hunk(fd, 0))
    assert (root / "f.txt").read_bytes() == b"a\r\nb\r\nc"


def test_lf_file_still_uses_git_apply(tmp_path: Path) -> None:
    root, repo = _crlf_setup(tmp_path, "input")
    write(root / "f.txt", b"a\nB\nc\n")
    (fd,) = run(repo.diff("f.txt"))
    assert run(repo.discard_hunk(fd, 0))
    assert (root / "f.txt").read_bytes() == b"a\nb\nc\n"


def test_stage_and_unstage_lines_with_autocrlf_true(tmp_path: Path) -> None:
    root, repo = _crlf_setup(tmp_path, "true", b"a\nb\nc\nd\n")
    work = b"a\r\nB\r\nc\r\nD\r\n"
    write(root / "f.txt", work)
    (fd,) = run(repo.diff("f.txt"))
    pick = [i for i, ln in enumerate(fd.hunks[0].lines) if ln.content in (b"b", b"B")]
    assert run(repo.stage_lines(fd, 0, pick))
    assert run(repo.show("", "f.txt")) == b"a\nB\nc\nd\n"
    assert (root / "f.txt").read_bytes() == work
    (staged,) = run(repo.diff("f.txt", staged=True))
    assert run(repo.unstage_hunk(staged, 0))
    assert run(repo.show("", "f.txt")) == b"a\nb\nc\nd\n"
    assert (root / "f.txt").read_bytes() == work


@pytest.mark.parametrize(
    ("encoding", "bom"), [("cp1250", b""), ("utf-8", b"\xef\xbb\xbf")], ids=["cp1250", "utf8-bom"]
)
def test_partial_stage_keeps_encoding_bytes(tmp_path: Path, encoding: str, bom: bytes) -> None:
    root, repo = _repo(tmp_path)

    def enc(s: str) -> bytes:
        return bom + s.encode(encoding)

    write(root / "f.txt", enc("zażółć\nśrodek\nkoniec\n"))
    commit_all(root, "base")
    write(root / "f.txt", enc("zażółć\nŚRODEK\nkoniec\nnowa gęślą\n"))
    (fd,) = run(repo.diff("f.txt"))
    new_line = "nowa gęślą".encode(encoding)
    pick = [
        i for i, ln in enumerate(fd.hunks[0].lines) if ln.kind != " " and ln.content != new_line
    ]
    assert run(repo.stage_lines(fd, 0, pick))
    assert run(repo.show("", "f.txt")) == enc("zażółć\nŚRODEK\nkoniec\n")
