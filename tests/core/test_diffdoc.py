from __future__ import annotations

import difflib
import json
import shutil
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
from tests.services.git.git_helpers import commit_all, init_repo, isolated_env, sh, write

from untitled3000.core.diffdoc import (
    Anchor,
    DiffDocument,
    Row,
    anchor,
    from_hunks,
    from_texts,
)
from untitled3000.core.gitdiff import FileDiff, build_patch, parse_diff

GIT = shutil.which("git")
needs_git = pytest.mark.skipif(GIT is None, reason="git not found on PATH")
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DIFF_ARGS = (
    "diff",
    "--no-color",
    "--no-ext-diff",
    "--no-textconv",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "--no-renames",
)

OLD = "".join(f"line {i}\n" for i in range(1, 21))


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("U3K_HOME", str(tmp_path / "u3k-home"))
    cfg = tmp_path / "gitcfg"
    cfg.mkdir()
    for k, v in isolated_env(cfg).items():
        monkeypatch.setenv(k, v)
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(k, raising=False)
    yield


def git_diff(tmp_path: Path, old: str | bytes | None, new: str | bytes | None) -> FileDiff:
    """A real ``git diff --no-index`` of two texts (None = the file does not exist)."""
    assert GIT is not None
    d = tmp_path / "nd"
    d.mkdir(exist_ok=True)
    paths: list[str] = []
    for name, data in (("old", old), ("new", new)):
        if data is None:
            paths.append("/dev/null")
            continue
        (d / name).write_bytes(data.encode() if isinstance(data, str) else data)
        paths.append(name)
    r = subprocess.run(
        [GIT, *DIFF_ARGS, "--no-index", "--", *paths],
        cwd=d,
        capture_output=True,
        check=False,
        creationflags=FLAGS,
    )
    assert r.returncode in (0, 1), r.stderr
    (fd,) = parse_diff(r.stdout)
    return fd


def kinds(doc: DiffDocument) -> str:
    return "".join("g" if r.kind == "gap" else r.kind for r in doc.rows)


# ------------------------------------------------------------------------- whole file


@needs_git
def test_whole_file_layout(tmp_path: Path) -> None:
    new = OLD.replace("line 3\n", "three\n").replace("line 15\n", "fifteen\nextra\n")
    fd = git_diff(tmp_path, OLD, new)
    assert len(fd.hunks) == 2
    doc = from_hunks(OLD, new, fd)
    assert doc.complete
    assert len(doc.rows) == 20 + 3  # 20 old lines + 3 added
    assert kinds(doc) == "  -+" + " " * 11 + "-++" + " " * 5
    # every old / new line appears once, in order
    assert [r.old for r in doc.rows if r.old is not None] == list(range(1, 21))
    assert [r.new for r in doc.rows if r.new is not None] == list(range(1, 22))
    assert [r.text for r in doc.rows if r.kind != "-"] == new.splitlines()
    # rows outside the hunks belong to no hunk; hunk rows point into fd.hunks
    h0, h1 = doc.hunks
    assert (h0.first, h0.last, h0.source, h0.header) == (0, 6, 0, fd.hunks[0].header)
    assert h0.header == "@@ -1,6 +1,6 @@"
    assert h1.source == 1 and doc.rows[h1.first].new == 12 and doc.rows[h1.last].old == 18
    assert all(r.hunk is None for r in doc.rows[h0.last + 1 : h1.first])
    for r in doc.rows[h1.first : h1.last + 1]:
        assert r.hunk == 1 and r.index is not None
        assert fd.hunks[1].lines[r.index].text == r.text
    assert doc.change_rows() == [2, 15]
    assert doc.split[:5] == ((0, 0), (1, 1), (2, 3), (4, 4), (5, 5))
    assert (15, 16) in doc.split and (-1, 17) in doc.split
    assert not any(r.no_eol or r.eol_changed for r in doc.rows)


@needs_git
def test_identical_texts_and_binary(tmp_path: Path) -> None:
    doc = from_hunks("a\nb\n", "a\nb\n", FileDiff("f", "f", "modified"))
    assert kinds(doc) == "  " and doc.complete and doc.hunks == ()
    assert doc.split == ((0, 0), (1, 1))
    binary = from_hunks("x", "y", FileDiff("f", "f", "modified", binary=True))
    assert binary.rows == () and binary.complete


# --------------------------------------------------------------------------- fallback


@needs_git
def test_hunks_only_on_mismatch(tmp_path: Path) -> None:
    new = OLD.replace("line 5\n", "five\n").replace("line 15\n", "fifteen\n")
    fd = git_diff(tmp_path, OLD, new)
    # the new text changed after the diff was made: a context line no longer matches
    stale = new.replace("line 17\n", "seventeen\n")
    doc = from_hunks(OLD, stale, fd)
    assert not doc.complete
    rows = doc.rows
    assert kinds(doc) == "g   -+   g   -+   g"
    assert (rows[0].gap, rows[0].gap_new) == (1, 1)  # line 1 before "@@ -2,7"
    assert (rows[9].gap, rows[9].gap_new) == (3, 3)  # lines 9..11
    assert (rows[-1].gap, rows[-1].gap_new) == (2, 2)  # lines 19..20 (known from the text)
    assert rows[1].old == 2 and rows[1].hunk == 0 and rows[1].index == 0
    assert doc.split[0] == (0, 0) and doc.split[4] == (4, 5)
    # a mismatch between hunks (outside every hunk) is caught too
    outside = new.replace("line 10\n", "ten\n")
    assert not from_hunks(OLD, outside, fd).complete
    # a changed line count after the last hunk
    assert not from_hunks(OLD, new + "more\n", fd).complete


@needs_git
def test_hunks_only_on_missing_text_and_max_lines(tmp_path: Path) -> None:
    new = OLD.replace("line 10\n", "ten\n")
    fd = git_diff(tmp_path, OLD, new)
    missing_old = from_hunks(None, new, fd)
    assert kinds(missing_old) == "g   -+   g"
    assert (missing_old.rows[-1].gap, missing_old.rows[-1].gap_new) == (7, 7)
    both_missing = from_hunks(None, None, fd)
    assert kinds(both_missing) == "g   -+   "  # what follows the last hunk is unknown
    assert not both_missing.complete
    too_big = from_hunks(OLD, new, fd, max_lines=19)
    assert kinds(too_big) == "g   -+   g" and not too_big.complete
    assert from_hunks(OLD, new, fd, max_lines=20).complete


@needs_git
def test_hunk_lines_decoded_with_the_hosts_encoding(tmp_path: Path) -> None:
    tail = "".join(f"pad {i}\n" for i in range(10))
    old = "zażółć\ngęślą\njaźń\n" + tail
    new = "zażółć\nGĘŚLĄ\njaźń\n" + tail
    fd = git_diff(tmp_path, old.encode("cp1250"), new.encode("cp1250"))
    doc = from_hunks(old, new, fd, encoding="cp1250")
    assert doc.complete
    assert [r.text for r in doc.rows[:4]] == ["zażółć", "gęślą", "GĘŚLĄ", "jaźń"]
    # decoded as UTF-8 the hunk lines do not match the texts → hunks only
    assert kinds(from_hunks(old, new, fd)) == " -+   g"
    assert kinds(from_hunks(old, new, fd, encoding="no-such-codec")) == " -+   g"


# ------------------------------------------------------------------------- line ends


@needs_git
def test_no_eol_at_end(tmp_path: Path) -> None:
    old, new = "a\nlast", "a\nlast\nmore"
    fd = git_diff(tmp_path, old, new)
    for doc in (from_hunks(old, new, fd), from_texts(old, new)):
        assert doc.complete
        assert [(r.kind, r.text, r.no_eol) for r in doc.rows] == [
            (" ", "a", False),
            ("-", "last", True),
            ("+", "last", False),
            ("+", "more", True),
        ]
        assert doc.split == ((0, 0), (1, 2), (-1, 3))
        assert doc.to_wire()["rows"][1][4] == 1  # FLAG_NO_EOL
    # unchanged unterminated last line outside the hunks
    old2 = "x\n" * 10 + "end"
    new2 = "y\n" + "x\n" * 9 + "end"
    doc = from_hunks(old2, new2, git_diff(tmp_path, old2, new2))
    assert doc.complete and doc.rows[-1].no_eol and doc.rows[-1].hunk is None


@needs_git
def test_crlf_file(tmp_path: Path) -> None:
    old = "".join(f"row {i}\r\n" for i in range(1, 11))
    new = old.replace("row 4\r\n", "ROW 4\r\n")
    fd = git_diff(tmp_path, old, new)
    assert fd.hunks[0].lines[0].content.endswith(b"\r")
    for doc in (from_hunks(old, new, fd), from_texts(old, new)):
        assert doc.complete
        assert all("\r" not in r.text for r in doc.rows)
        assert [(r.kind, r.text) for r in doc.rows if r.kind != " "] == [
            ("-", "row 4"),
            ("+", "ROW 4"),
        ]
        assert not any(r.eol_changed for r in doc.rows)


@needs_git
def test_eol_only_change(tmp_path: Path) -> None:
    old = "a\r\nb\r\nc\r\n"
    new = "a\r\nb\nc\r\n"
    fd = git_diff(tmp_path, old, new)
    for doc in (from_hunks(old, new, fd), from_texts(old, new)):
        assert [(r.kind, r.text, r.eol_changed) for r in doc.rows] == [
            (" ", "a", False),
            ("-", "b", True),
            ("+", "b", True),
            (" ", "c", False),
        ]
        wire = doc.to_wire()
        assert wire["rows"][1][4] == 2 and wire["rows"][2][4] == 2  # FLAG_EOL_CHANGED
        assert wire["rows"][1][7] == [] and wire["rows"][2][7] == []
    # whitespace ignored: the "\r" is whitespace, nothing changed
    ws = from_texts(old, new, ignore_whitespace=True)
    assert kinds(ws) == "   " and ws.hunks == ()


# --------------------------------------------------------------------- added / deleted


@needs_git
def test_added_and_deleted_files(tmp_path: Path) -> None:
    text = "one\ntwo\n"
    added = git_diff(tmp_path, None, text)
    assert added.status == "added" and added.old_path is None
    for doc in (from_hunks(None, text, added), from_hunks("", text, added)):
        assert doc.complete and kinds(doc) == "++"
        assert [r.new for r in doc.rows] == [1, 2] and doc.split == ((-1, 0), (-1, 1))
        assert doc.hunks[0].header == "@@ -0,0 +1,2 @@"
    deleted = git_diff(tmp_path, text, None)
    assert deleted.status == "deleted"
    doc = from_hunks(text, None, deleted)
    assert doc.complete and kinds(doc) == "--" and doc.split == ((0, -1), (1, -1))
    # computed: None = empty
    assert kinds(from_texts(None, text)) == "++"
    assert from_texts(None, text).hunks[0].header == "@@ -0,0 +1,2 @@"
    assert kinds(from_texts(text, "")) == "--"
    assert from_texts(text, None).hunks[0].header == "@@ -1,2 +0,0 @@"
    empty = from_texts(None, None)
    assert empty.rows == () and empty.complete


# --------------------------------------------------------------------- split pairing


def test_split_pairing_with_fillers() -> None:
    old = "keep\nr1\nr2\nr3\nmid\nx\nend\n"
    new = "keep\na1\nmid\ny1\ny2\nend\n"
    doc = from_texts(old, new)
    assert kinds(doc) == " ---+ -++ "
    assert doc.split == (
        (0, 0),
        (1, 4),
        (2, -1),
        (3, -1),
        (5, 5),
        (6, 7),
        (-1, 8),
        (9, 9),
    )
    assert doc.change_rows() == [1, 6]
    # every row appears exactly once in the split pairs
    seen = sorted({x for pair in doc.split for x in pair if x >= 0})
    assert seen == list(range(len(doc.rows)))


# ------------------------------------------------------------------- computed builder


def test_from_texts_hunks_and_context_gaps() -> None:
    new = (
        OLD.replace("line 5\n", "five\n")
        .replace("line 6\n", "six\n")
        .replace("line 18\n", "eighteen\n")
    )
    whole = from_texts(OLD, new)
    assert whole.complete and len(whole.rows) == 23
    assert [h.header for h in whole.hunks] == ["@@ -2,8 +2,8 @@", "@@ -15,6 +15,6 @@"]
    assert all(h.source is None for h in whole.hunks)
    assert all(r.index is None for r in whole.rows)
    assert whole.rows[0].hunk is None and whole.rows[1].hunk == 0
    gapped = from_texts(OLD, new, context=1)
    assert not gapped.complete
    assert kinds(gapped) == "g --++ g -+ g"
    assert [(r.gap, r.gap_new) for r in gapped.rows if r.kind == "gap"] == [
        (3, 3),
        (9, 9),
        (1, 1),
    ]
    assert [h.header for h in gapped.hunks] == ["@@ -4,4 +4,4 @@", "@@ -17,3 +17,3 @@"]
    # changes within 2 * context lines merge into one hunk
    assert len(from_texts(OLD, new, context=6).hunks) == 1
    assert kinds(from_texts(OLD, OLD, context=3)) == "g"


def test_ignore_whitespace() -> None:
    old = "def f():\n    return 1\nx = [1,2]\ny = 0\n"
    new = "def f():\n        return 1\nx = [1, 2]\ny = 1\n"
    plain = from_texts(old, new)
    assert kinds(plain) == " ---+++"
    ws = from_texts(old, new, ignore_whitespace=True)
    assert kinds(ws) == "   -+"
    # context rows show the real (new) text; the changed pair keeps its own texts
    assert [r.text for r in ws.rows] == [
        "def f():",
        "        return 1",
        "x = [1, 2]",
        "y = 0",
        "y = 1",
    ]
    assert ws.rows[1].old == 2 and ws.rows[1].new == 2
    assert ws.hunks[0].source is None and ws.lines_in(range(len(ws.rows))) == {}


# --------------------------------------------------------------------- rows / anchor


def test_row_of_and_anchor() -> None:
    old = "a\nb\nc\nd\n"
    new = "a\nB\nc\nd\ne\n"
    doc = from_texts(old, new)
    assert kinds(doc) == " -+  +"
    assert doc.row_of("old", 2) == 1 and doc.row_of("new", 2) == 2
    assert doc.row_of("old", 3) == doc.row_of("new", 3) == 3
    assert doc.row_of("new", 5) == 5 and doc.row_of("old", 5) is None
    assert doc.row_of("new", 99) is None
    assert anchor(doc, "new", 2) == Anchor(2, None)
    assert anchor(doc, "new", 4, start_line=2) == Anchor(4, 2)
    assert anchor(doc, "new", 3, "old", 2) == Anchor(3, 1)
    assert anchor(doc, "new", 2, start_line=4) == Anchor(2, None)  # start after the end
    assert anchor(doc, "new", 3, start_line=42) == Anchor(3, None)
    assert anchor(doc, "old", 9) is None
    gapped = from_texts(OLD, OLD.replace("line 10\n", "ten\n"), context=1)
    assert anchor(gapped, "new", 2) is None and anchor(gapped, "new", 10) is not None


# ------------------------------------------------------------------------------ wire


def test_to_wire_shape_styles_and_words() -> None:
    old = "import os\nx = compute('😀', alpha)\n"
    new = "import os\nx = compute('😀', beta)\n"
    doc = from_texts(old, new)
    wire = doc.to_wire({0: [(0, 6, 5), (6, 3, 0)]})
    assert set(wire) == {"rows", "hunks", "split", "complete"}
    assert wire["rows"][0] == [" ", 1, 1, 0, 0, "import os", [[0, 6, 5], [6, 3, 0]], []]
    # "x = compute('" = 13 units, the emoji 2, "', " 3 → the word starts at 18
    assert wire["rows"][1] == ["-", 2, None, 0, 0, "x = compute('😀', alpha)", [], [[18, 5]]]
    assert wire["rows"][2][7] == [[18, 4]]
    assert wire["hunks"] == [{"first": 0, "last": 2, "header": "@@ -1,2 +1,2 @@", "stage": False}]
    assert wire["split"] == [[0, 0], [1, 2]] and wire["complete"] is True
    assert doc.to_wire(word_diff=False)["rows"][1][7] == []
    gap = from_texts(OLD, OLD.replace("line 10\n", "ten\n"), context=0).to_wire()["rows"][0]
    assert gap == ["gap", None, None, None, 0, "", [9, 9], []]
    json.dumps(wire)  # plain JSON types only


@needs_git
def test_to_wire_marks_stageable_hunks(tmp_path: Path) -> None:
    new = OLD.replace("line 4\n", "four\n")
    doc = from_hunks(OLD, new, git_diff(tmp_path, OLD, new))
    assert doc.to_wire()["hunks"][0]["stage"] is True
    assert doc.to_wire()["rows"][3][3] == 0


# ----------------------------------------------------- lines_in → build_patch → git apply


def show(repo: Path, spec: str) -> bytes:
    return sh(repo, "show", spec)


def apply_cached(repo: Path, patch: bytes) -> None:
    sh(repo, "apply", "--cached", "--whitespace=nowarn", "-", input=patch)


@needs_git
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_lines_in_build_patch_round_trip(tmp_path: Path, eol: str) -> None:
    repo = init_repo(tmp_path / "repo")
    lines = [f"line {i}" for i in range(1, 21)]
    head = eol.join(lines) + eol
    write(repo / "f.txt", head)
    commit_all(repo, "base")
    work_lines = list(lines)
    work_lines[2] = "three"  # modify line 3
    work_lines.insert(10, "A")  # insert after line 10
    work_lines.insert(11, "B")
    del work_lines[15]  # delete "line 15"
    work = eol.join(work_lines)  # and drop the final newline
    write(repo / "f.txt", work)
    (fd,) = parse_diff(sh(repo, *DIFF_ARGS, "--", "f.txt"))
    doc = from_hunks(head, work, fd)
    assert doc.complete
    row = {(r.kind, r.text): i for i, r in enumerate(doc.rows)}
    # select: the "line 3" → "three" pair, "A", and a context row (ignored)
    picked = [row[("-", "line 3")], row[("+", "three")], row[("+", "A")], row[(" ", "line 1")]]
    sel = doc.lines_in(picked)
    assert set(sel) == {0, 1} and len(sel[0]) == 2
    assert [fd.hunks[1].lines[i].text for i in sel[1]] == ["A"]
    patch = build_patch(fd, sel)
    assert patch is not None
    apply_cached(repo, patch)
    staged = list(lines)
    staged[2] = "three"
    staged.insert(10, "A")
    assert show(repo, ":f.txt") == (eol.join(staged) + eol).encode()
    # unstage "A" again from the staged diff (HEAD → index, reverse)
    (sfd,) = parse_diff(sh(repo, *DIFF_ARGS, "--cached", "--", "f.txt"))
    sdoc = from_hunks(head, eol.join(staged) + eol, sfd)
    assert sdoc.complete
    a_row = next(i for i, r in enumerate(sdoc.rows) if r.kind == "+" and r.text == "A")
    patch = build_patch(sfd, sdoc.lines_in([a_row]), reverse=True)
    assert patch is not None
    apply_cached(repo, patch)
    staged.remove("A")
    assert show(repo, ":f.txt") == (eol.join(staged) + eol).encode()
    # the rest, from the worktree diff: every change row → index == worktree
    (wfd,) = parse_diff(sh(repo, *DIFF_ARGS, "--", "f.txt"))
    wdoc = from_hunks(eol.join(staged) + eol, work, wfd)
    assert wdoc.complete
    patch = build_patch(wfd, wdoc.lines_in(range(len(wdoc.rows))))
    assert patch is not None
    apply_cached(repo, patch)
    assert show(repo, ":f.txt") == work.encode()


def test_lines_in_ignores_context_gaps_and_computed_hunks() -> None:
    computed = from_texts("a\n", "b\n")
    assert computed.lines_in([0, 1, 5, -1]) == {}
    doc = DiffDocument(
        (Row(" ", 1, 1, "x"), Row("gap", None, None, "", gap=3, gap_new=3)),
        (),
        ((0, 0), (1, 1)),
        False,
    )
    assert doc.lines_in([0, 1]) == {}


# ------------------------------------------------------------------------ performance


def unified(old: str, new: str) -> FileDiff:
    """A FileDiff from difflib (texts ending with a newline), no git needed."""
    body = difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True), "a/f", "b/f", n=3
    )
    (fd,) = parse_diff(("diff --git a/f b/f\n" + "".join(body)).encode())
    return fd


def big_pair(n: int) -> tuple[str, str]:
    old_lines = [f"    value_{i} = compute(alpha, beta, {i})  # comment {i % 7}" for i in range(n)]
    new_lines = list(old_lines)
    for i in range(5, n, 50):  # a change every 50 lines (~2 % of the file)
        new_lines[i] = new_lines[i].replace("beta", "gamma")
        new_lines.insert(i + 1, f"    extra_{i} = {i}")
    return "\n".join(old_lines) + "\n", "\n".join(new_lines) + "\n"


def test_performance_5000_lines() -> None:
    old, new = big_pair(5000)
    fd = unified(old, new)
    t0 = time.perf_counter()
    doc = from_hunks(old, new, fd)
    wire = doc.to_wire()
    t1 = time.perf_counter()
    doc2 = from_texts(old, new)
    doc2.to_wire()
    t2 = time.perf_counter()
    assert doc.complete and doc2.complete
    assert len(wire["rows"]) == len(doc.rows) > 5000
    # the target is well under 150 ms each; the bound is generous (loaded CI machines)
    assert t1 - t0 < 1.5, f"from_hunks + to_wire took {t1 - t0:.3f} s"
    assert t2 - t1 < 1.5, f"from_texts + to_wire took {t2 - t1:.3f} s"
