"""GUI tests for the git UI against real temporary repositories (isolated git config)."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.ui.conftest import pump, wait_project
from untitled3000.ui.editor import git_decor
from untitled3000.ui.editor.styling import MARGIN_GIT

GIT = shutil.which("git")
TEXT = "".join(f"line {i}\n" for i in range(1, 21))


# ------------------------------------------------------------------------------- helpers


@pytest.fixture(autouse=True)
def _git_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the user's git config (signing, hooks, credential helpers) out of the tests."""
    if GIT is None:
        pytest.skip("git not found on PATH")
    empty = tmp_path / "empty-gitconfig"
    empty.write_text("")
    for k, v in {
        "GIT_CONFIG_GLOBAL": str(empty),
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }.items():
        monkeypatch.setenv(k, v)
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(k, raising=False)


def sh(cwd: Path, *args: str, check: bool = True) -> str:
    assert GIT is not None
    r = subprocess.run(
        [GIT, *args],
        cwd=cwd,
        capture_output=True,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if check and r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {r.stderr.decode(errors='replace')}")
    return r.stdout.decode("utf-8", "replace")


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    sh(root, "init", "-q", "-b", "main")
    for k, v in (
        ("user.name", "Test User"),
        ("user.email", "test@example.com"),
        ("core.autocrlf", "false"),
        ("commit.gpgsign", "false"),
    ):
        sh(root, "config", k, v)
    write(root / "a.txt", TEXT)
    write(root / "src" / "b.txt", "bee\n")
    sh(root, "add", "-A")
    sh(root, "commit", "-q", "-m", "first commit")
    return root.resolve()


def fast(frame: Any) -> None:
    """Short debounces so the tests don't wait for the defaults."""
    from untitled3000.core.settings import parse_settings_object

    frame.app.settings.set_layer("user", parse_settings_object({"git": {"status_debounce_ms": 20}}))


def started(frame: Any) -> Any:
    fast(frame)
    assert pump(lambda: frame.git.started, timeout=10)
    return frame.git


def open_doc(frame: Any, path: Path) -> Any:
    """Open ``path`` and wait until the git bridge tracks it (index text loaded)."""
    started(frame)
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path) is not None, timeout=5)
    view = frame.find_view(path)
    assert pump(lambda: view.git_doc is not None and view.git_doc.base is not None, timeout=10), (
        "git doc not attached"
    )
    assert pump(lambda: view.git_doc.computed == view.change_counter, timeout=5)
    return view


def state_of(frame: Any, root: Path) -> Any:
    st = frame.app.git.state_of(root)
    assert st is not None
    return st


def wait_status(frame: Any, root: Path, pred: Any, timeout: float = 10) -> Any:
    st = state_of(frame, root)
    frame.app.git.refresh(st, delay=0)
    assert pump(lambda: st.status is not None and pred(st.status), timeout=timeout)
    return st


def show_pane(frame: Any, root: Path) -> Any:
    frame.run_command("view.toggle_git")
    pane = frame.git_pane
    assert pump(lambda: pane.built and pane.state is not None, timeout=10)
    return pane


def markers(view: Any, line: int) -> int:
    return view.MarkerGet(line)


# ------------------------------------------------------------------------------- decorations


def test_gutter_bars_and_blame_annotation(u3k, tmp_path: Path) -> None:
    p = tmp_path / "plain.py"
    p.write_bytes(b"a\nb\nc\nd\ne\n")
    u3k.open_file(p)
    assert pump(lambda: u3k.find_view(p.resolve()) is not None)
    view = u3k.find_view(p.resolve())
    git_decor.define(view, u3k.app.theme)
    git_decor.show_gutter(
        view,
        [(git_decor.ADDED, 0, 2), (git_decor.MODIFIED, 3, 1), (git_decor.DELETED, 4, 0)],
    )
    assert view.GetMarginWidth(MARGIN_GIT) == 4
    m = git_decor.MARKERS
    assert view.MarkerGet(0) & (1 << m[git_decor.ADDED])
    assert view.MarkerGet(1) & (1 << m[git_decor.ADDED])
    assert not view.MarkerGet(2) & git_decor.MARKER_MASK
    assert view.MarkerGet(3) & (1 << m[git_decor.MODIFIED])
    assert view.MarkerGet(4) & (1 << m[git_decor.DELETED])
    git_decor.show_blame(view, 1, "Marcin, 2 days ago · Fix things")
    assert view.EOLAnnotationGetText(1) == "Marcin, 2 days ago · Fix things"
    git_decor.show_blame(view, None)
    assert view.EOLAnnotationGetText(1) == ""
    git_decor.clear_gutter(view)
    assert view.GetMarginWidth(MARGIN_GIT) == 0
    assert not view.MarkerGet(0) & git_decor.MARKER_MASK


def test_gutter_repaint_touches_only_the_changed_lines(u3k, tmp_path: Path) -> None:
    """W-17: after a typing pause only the lines whose bars changed are touched."""
    p = tmp_path / "many.py"
    p.write_bytes(b"x\n" * 50)
    u3k.open_file(p)
    assert pump(lambda: u3k.find_view(p.resolve()) is not None)
    view = u3k.find_view(p.resolve())
    git_decor.define(view, u3k.app.theme)
    m = git_decor.MARKERS
    painted = git_decor.show_gutter(view, [(git_decor.ADDED, 0, 30)])
    adds: list[int] = []
    deletes: list[int] = []
    real_add, real_delete = view.MarkerAdd, view.MarkerDelete
    view.MarkerAdd = lambda ln, mk: (adds.append(ln), real_add(ln, mk))[1]
    view.MarkerDelete = lambda ln, mk: (deletes.append(ln), real_delete(ln, mk))
    painted = git_decor.show_gutter(
        view, [(git_decor.ADDED, 0, 30), (git_decor.MODIFIED, 40, 1)], painted=painted
    )
    assert adds == [40] and deletes == []
    assert view.MarkerGet(40) & (1 << m[git_decor.MODIFIED])
    assert all(view.MarkerGet(i) & (1 << m[git_decor.ADDED]) for i in range(30))
    git_decor.show_gutter(view, [(git_decor.ADDED, 0, 28)], painted=painted)
    assert sorted(deletes) == [28, 29, 40] and adds == [40]
    assert not view.MarkerGet(28) & git_decor.MARKER_MASK
    assert not view.MarkerGet(40) & git_decor.MARKER_MASK
    assert view.MarkerGet(27) & (1 << m[git_decor.ADDED])


def test_gutter_follows_buffer_edits(u3k, repo: Path) -> None:
    view = open_doc(u3k, repo / "a.txt")
    added = 1 << git_decor.MARKERS[git_decor.ADDED]
    modified = 1 << git_decor.MARKERS[git_decor.MODIFIED]
    deleted = 1 << git_decor.MARKERS[git_decor.DELETED]
    assert view.GetMarginWidth(MARGIN_GIT) == 4  # tracked file: the bar margin is there
    view.GotoLine(2)
    view.InsertText(view.PositionFromLine(2), "inserted\n")  # new line 2
    pos = view.PositionFromLine(6)
    view.SetTargetRange(pos, view.GetLineEndPosition(6))
    view.ReplaceTarget("changed")  # line 6 ("line 6") modified
    start = view.PositionFromLine(10)
    view.DeleteRange(start, view.PositionFromLine(11) - start)  # "line 10" deleted
    assert pump(lambda: bool(markers(view, 2) & added and markers(view, 6) & modified), timeout=5)
    assert markers(view, 10) & deleted
    assert not markers(view, 0) & git_decor.MARKER_MASK
    # next / previous change walk the gutter blocks
    view.GotoLine(0)
    u3k.run_command("git.next_change")
    assert view.GetCurrentLine() == 2
    u3k.run_command("git.next_change")
    assert view.GetCurrentLine() == 6
    u3k.run_command("git.prev_change")
    assert view.GetCurrentLine() == 2
    # undoing everything clears the bars
    while view.CanUndo():
        view.Undo()
    assert pump(lambda: not any(markers(view, i) & git_decor.MARKER_MASK for i in range(20)))


def test_untracked_file_has_no_gutter(u3k, repo: Path) -> None:
    p = write(repo / "new.txt", "fresh\n")
    started(u3k)
    u3k.open_file(p)
    assert pump(lambda: u3k.find_view(p) is not None and u3k.find_view(p).git_doc is not None)
    view = u3k.find_view(p)
    wait_status(u3k, repo, lambda s: s.get("new.txt") is not None)
    assert pump(lambda: view.git_doc.base_key is not None and view.git_doc.computed >= 0)
    assert view.GetMarginWidth(MARGIN_GIT) == 0
    assert view.git_doc.base is None


def test_inline_blame_for_committed_and_edited_lines(u3k, repo: Path) -> None:
    view = open_doc(u3k, repo / "a.txt")
    view.GotoLine(3)
    u3k._on_caret_moved(view)
    assert pump(lambda: "first commit" in view.EOLAnnotationGetText(3), timeout=10)
    text = view.EOLAnnotationGetText(3)
    assert "Test User, just now · first commit" in text
    # an edited line is "not committed yet" once the typing stopped
    view.InsertText(view.PositionFromLine(3), "xx")
    assert pump(lambda: "not committed yet" in view.EOLAnnotationGetText(3), timeout=10)
    # moving to another line moves the annotation (cached blame of this text version)
    view.GotoLine(5)
    u3k._on_caret_moved(view)
    assert pump(lambda: "first commit" in view.EOLAnnotationGetText(5))
    assert view.EOLAnnotationGetText(3) == ""
    u3k.run_command("git.blame_toggle")
    assert view.EOLAnnotationGetText(5) == ""
    assert not u3k.git.blame_on()


def test_inline_blame_of_a_long_file_asks_for_the_lines_around_the_caret(u3k, repo: Path) -> None:
    """W-17: a long file is blamed ±200 lines around the caret, again when it leaves them."""
    write(repo / "long.txt", "".join(f"row {i}\n" for i in range(1000)))
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", "long file")
    view = open_doc(u3k, repo / "long.txt")
    doc = view.git_doc
    view.GotoLine(100)
    u3k._on_caret_moved(view)
    assert pump(lambda: "long file" in view.EOLAnnotationGetText(100), timeout=10)
    assert doc.blame_range == (0, 400) and max(doc.blame) == 400
    view.GotoLine(999)  # outside: blamed again, to the end of the file
    u3k._on_caret_moved(view)
    assert pump(lambda: "long file" in view.EOLAnnotationGetText(999), timeout=10)
    assert doc.blame_range[0] == 599 and min(doc.blame) == 599 and max(doc.blame) == 999
    view.GotoLine(1000)  # the empty line after the last line break: no new blame
    u3k._on_caret_moved(view)
    pump(lambda: False, timeout=0.5)
    assert not doc.blame_running and doc.blame_range[0] == 599


# ------------------------------------------------------------------------------- file tree


def test_file_tree_colours(u3k, repo: Path) -> None:
    write(repo / "a.txt", TEXT + "more\n")
    write(repo / "src" / "new.txt", "new\n")
    git = started(u3k)
    u3k.open_folder(repo, restore=False)
    wait_project(u3k)
    sb = u3k.sidebar
    assert pump(lambda: sb.find_item(repo / "src") is not None and sb.find_item(repo / "a.txt"))
    sb.tree.Expand(sb.find_item(repo / "src"))
    assert pump(lambda: sb.find_item(repo / "src" / "new.txt") is not None)
    modified, untracked = git.tree_colour("modified"), git.tree_colour("untracked")
    assert pump(lambda: sb.colour_of(repo / "a.txt") == modified, timeout=10)
    assert sb.colour_of(repo / "src" / "new.txt") == untracked
    assert sb.colour_of(repo / "src") == untracked  # folder: its most important child
    assert sb.colour_of(repo / "src" / "b.txt") == sb._fg
    # committing everything takes the colours away
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", "second")
    u3k.app.git.refresh(state_of(u3k, repo), delay=0)
    assert pump(lambda: sb.colour_of(repo / "a.txt") == sb._fg, timeout=10)
    assert sb.colour_of(repo / "src") == sb._fg


def test_git_init_after_opening_is_picked_up(
    u3k, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # "no repository here" was cached for the whole session
    from untitled3000.ui.git import hub as hub_mod

    folder = (tmp_path / "plain").resolve()
    write(folder / "a.txt", TEXT)
    git = started(u3k)
    u3k.open_folder(folder, restore=False)
    wait_project(u3k)
    u3k.open_file(folder / "a.txt")
    assert pump(lambda: u3k.find_view(folder / "a.txt") is not None, timeout=5)
    view = u3k.find_view(folder / "a.txt")
    key = hub_mod.path_key(folder)
    assert pump(lambda: key in git.hub._dirs and git.hub._dirs[key] is None, timeout=10)
    assert git.project_state is None and view.git_doc is None
    sh(folder, "init", "-q", "-b", "main")
    monkeypatch.setattr(hub_mod, "NEGATIVE_TTL", 0.0)
    git.activated(True)  # back in the window after "git init" in a terminal
    assert pump(lambda: git.project_state is not None, timeout=10)
    assert pump(lambda: view.git_doc is not None, timeout=10)


# ------------------------------------------------------------------------------- pane


def test_pane_stage_unstage_discard_files(u3k, repo: Path, monkeypatch) -> None:
    from untitled3000.ui.git import dialogs

    write(repo / "a.txt", TEXT.replace("line 3\n", "line three\n"))
    write(repo / "u.txt", "untracked\n")
    view = open_doc(u3k, repo / "a.txt")
    assert view is not None
    pane = show_pane(u3k, repo)
    assert pump(lambda: pane.files("changes") == ["a.txt"] and pane.files("untracked"))
    assert pane.files("untracked") == ["u.txt"]
    pane.select([pane.file_item("changes", "a.txt")])
    pane.act("stage")
    assert pump(lambda: pane.files("staged") == ["a.txt"] and not pane.files("changes"))
    pane.select([pane.file_item("staged", "a.txt")])
    pane.act("unstage")
    assert pump(lambda: pane.files("changes") == ["a.txt"] and not pane.files("staged"))
    # discard asks first: "Cancel" keeps the change
    answers: list[str] = []
    monkeypatch.setattr(dialogs, "confirm", lambda parent, msg, **kw: answers.append(msg) or False)
    pane.select([pane.file_item("changes", "a.txt")])
    pane.act("discard")
    assert answers and "a.txt" in answers[0]
    assert "line three" in (repo / "a.txt").read_text()
    monkeypatch.setattr(dialogs, "confirm", lambda parent, msg, **kw: answers.append(msg) or True)
    pane.select([pane.file_item("changes", "a.txt"), pane.file_item("untracked", "u.txt")])
    pane.act("discard")
    assert "DELETE" in answers[-1] and "u.txt" in answers[-1]
    # git rewrites the file (delete + rename): it can be missing / locked for a moment
    assert pump(lambda: _read(repo / "a.txt") == TEXT and not (repo / "u.txt").exists())
    assert pump(lambda: not pane.files("changes") and not pane.files("untracked"))


def _two_hunks(repo: Path) -> None:
    write(repo / "a.txt", TEXT.replace("line 2\n", "line TWO\n").replace("line 18\n", "line 18!\n"))


def _hunk_items(pane: Any, section: str, rel: str) -> list[Any]:
    item = pane.file_item(section, rel)
    assert item is not None
    pane.tree.Expand(item)
    assert pump(lambda: pane._data(pane.children(pane.file_item(section, rel))[0]).kind == "hunk")
    return pane.children(pane.file_item(section, rel))


def test_pane_stage_hunk_and_lines(u3k, repo: Path) -> None:
    _two_hunks(repo)
    open_doc(u3k, repo / "a.txt")
    pane = show_pane(u3k, repo)
    assert pump(lambda: pane.files("changes") == ["a.txt"])
    hunks = _hunk_items(pane, "changes", "a.txt")
    assert len(hunks) == 2
    pane.select([hunks[1]])
    pane.act("stage")
    assert pump(lambda: "line 18!" in sh(repo, "diff", "--cached"))
    cached = sh(repo, "diff", "--cached")
    assert "line TWO" not in cached
    assert pump(lambda: pane.files("staged") == ["a.txt"] and pane.files("changes") == ["a.txt"])
    # unstage that hunk again from the Staged section
    staged = _hunk_items(pane, "staged", "a.txt")
    pane.select([staged[0]])
    pane.act("unstage")
    assert pump(lambda: sh(repo, "diff", "--cached") == "")
    # stage a single "+" line of the first hunk: its "-" line stays unstaged context
    hunks = _hunk_items(pane, "changes", "a.txt")
    lines = pane.children(hunks[0])
    plus = next(i for i in lines if pane.tree.GetItemText(i).startswith("+"))
    pane.select([plus])
    pane.act("stage")
    assert pump(lambda: "+line TWO" in sh(repo, "diff", "--cached"))
    assert "-line 2" not in sh(repo, "diff", "--cached")


def _read(path: Path) -> str | None:
    try:
        return path.read_text()
    except OSError:
        return None


def test_hunk_commands_at_caret(u3k, repo: Path, monkeypatch) -> None:
    from untitled3000.ui.git import dialogs

    _two_hunks(repo)
    view = open_doc(u3k, repo / "a.txt")
    view.GotoLine(17)  # "line 18!"
    u3k.run_command("git.stage_hunk")
    assert pump(lambda: "line 18!" in sh(repo, "diff", "--cached"), timeout=10)
    assert "line TWO" not in sh(repo, "diff", "--cached")
    wait_status(u3k, repo, lambda s: s.get("a.txt") is not None and s.get("a.txt").index == "M")
    u3k.run_command("git.unstage_hunk")
    assert pump(lambda: sh(repo, "diff", "--cached") == "", timeout=10)
    monkeypatch.setattr(dialogs, "confirm", lambda *a, **kw: True)
    view.GotoLine(1)  # "line TWO"
    u3k.run_command("git.discard_hunk")
    # git rewrites the file (delete + rename): it can be missing / locked for a moment
    assert pump(lambda: "line TWO" not in (_read(repo / "a.txt") or "line TWO"), timeout=10)
    assert "line 18!" in (repo / "a.txt").read_text()


def test_commit_amend_and_hook_errors(u3k, repo: Path) -> None:
    write(repo / "a.txt", TEXT + "added\n")
    open_doc(u3k, repo / "a.txt")
    pane = show_pane(u3k, repo)
    assert pump(lambda: pane.files("changes") == ["a.txt"])
    pane.commit()  # empty message → readable error, nothing happens
    assert pane.output.IsShown() and "message" in pane.output.GetValue()
    pane.select([pane.section_item("changes")])
    pane.act("stage")
    assert pump(lambda: pane.files("staged") == ["a.txt"])
    pane.message.SetValue("Add a line\n\nBody text")
    pane.commit()
    assert pump(lambda: sh(repo, "log", "-1", "--format=%s") == "Add a line\n", timeout=10)
    assert pump(lambda: pane.message.GetValue() == "" and not pane.files("staged"))
    assert not pane.output.IsShown()
    count = sh(repo, "rev-list", "--count", "HEAD")
    # amend: the last message is filled in
    pane.set_amend(True)
    assert pump(lambda: pane.message.GetValue() == "Add a line\n\nBody text")
    pane.message.SetValue("Add a line (amended)")
    pane.commit()
    assert pump(lambda: sh(repo, "log", "-1", "--format=%s") == "Add a line (amended)\n")
    assert sh(repo, "rev-list", "--count", "HEAD") == count
    assert pump(lambda: not pane.amend.GetValue())
    # a rejecting pre-commit hook: its output is shown in full
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho 'lint: 3 problems found' >&2\nexit 1\n", newline="\n")
    hook.chmod(0o755)  # POSIX git skips hooks that are not executable
    write(repo / "a.txt", TEXT)
    sh(repo, "add", "-A")
    wait_status(u3k, repo, lambda s: bool(s.staged))
    u3k.run_command("git.commit", {"message": "Blocked"})
    assert pump(lambda: pane.output.IsShown(), timeout=10)
    assert "lint: 3 problems found" in pane.output.GetValue()
    assert sh(repo, "log", "-1", "--format=%s") == "Add a line (amended)\n"


def test_branch_checkout_and_create(u3k, repo: Path) -> None:
    from untitled3000.ui.main_frame import SB_GIT

    sh(repo, "branch", "feature")
    open_doc(u3k, repo / "a.txt")
    st = wait_status(u3k, repo, lambda s: s.branch.head == "main")
    assert pump(lambda: u3k.status.GetStatusText(SB_GIT) == "main")
    u3k.run_command("git.checkout_branch", {"name": "feature"})
    assert pump(lambda: st.status.branch.head == "feature", timeout=10)
    assert pump(lambda: u3k.status.GetStatusText(SB_GIT) == "feature")
    u3k.run_command("git.create_branch", {"name": "topic/x"})
    assert pump(lambda: st.status.branch.head == "topic/x", timeout=10)
    assert sh(repo, "branch", "--show-current").strip() == "topic/x"
    # the quick panel lists the branches
    u3k.run_command("git.checkout_branch")
    assert pump(lambda: u3k.palette is not None and u3k.palette.IsShown())
    names = [it.text for it in u3k.palette.items]
    assert {"main", "feature", "topic/x"} <= set(names)
    u3k.palette.dismiss()


def test_diff_tab(u3k, repo: Path) -> None:
    """The text diff tab (``diff.web_view`` off; the diff view: tests/ui/diffview)."""
    from untitled3000.core.settings import parse_settings_object

    write(repo / "a.txt", TEXT.replace("line 5\n", "line five\n"))
    view = open_doc(u3k, repo / "a.txt")
    u3k.app.settings.set_layer(
        "user",
        parse_settings_object({"git": {"status_debounce_ms": 20}, "diff": {"web_view": False}}),
    )
    before = len(u3k.views())
    u3k.focus_view(view)
    u3k.run_command("git.diff_file")
    assert pump(lambda: len(u3k.views()) == before + 1, timeout=10)
    diff = u3k.active_view()
    assert diff.buffer.syntax == "diff"
    assert diff.buffer.display_name == "a.txt (diff)"
    assert diff.GetReadOnly() and not diff.dirty
    text = diff.GetText()
    assert "-line 5" in text and "+line five" in text
    u3k.focus_view(view)
    u3k.run_command("git.diff_file_staged")
    assert pump(lambda: len(u3k.views()) == before + 2, timeout=10)
    assert "no staged changes" in u3k.active_view().GetText()


def _conflict(repo: Path) -> None:
    sh(repo, "checkout", "-q", "-b", "other")
    write(repo / "a.txt", TEXT.replace("line 4\n", "line 4 theirs\n"))
    sh(repo, "commit", "-q", "-am", "theirs")
    sh(repo, "checkout", "-q", "main")
    write(repo / "a.txt", TEXT.replace("line 4\n", "line 4 ours\n"))
    sh(repo, "commit", "-q", "-am", "ours")
    sh(repo, "merge", "other", check=False)


def test_conflict_highlight_accept_and_stage_on_save(u3k, repo: Path) -> None:
    _conflict(repo)
    started(u3k)
    path = repo / "a.txt"
    u3k.open_file(path)
    assert pump(lambda: u3k.find_view(path) is not None and u3k.find_view(path).git_doc)
    view = u3k.find_view(path)
    assert pump(lambda: bool(view.git_doc.conflicts), timeout=10)
    (c,) = view.git_doc.conflicts
    ours = 1 << git_decor.CONFLICT_MARKERS[git_decor.OURS]
    theirs = 1 << git_decor.CONFLICT_MARKERS[git_decor.THEIRS]
    assert view.MarkerGet(c.ours.start) & ours
    assert view.MarkerGet(c.theirs.start) & theirs
    st = wait_status(u3k, repo, lambda s: bool(s.conflicted))
    pane = show_pane(u3k, repo)
    assert pump(lambda: pane.files("conflicts") == ["a.txt"])
    view.GotoLine(0)
    u3k.run_command("git.next_conflict")
    assert view.GetCurrentLine() == c.start
    u3k.run_command("git.accept_theirs")
    assert "<<<<<<<" not in view.GetText()
    assert "line 4 theirs" in view.GetText() and "line 4 ours" not in view.GetText()
    view.Undo()  # one undo step brings the block back
    assert "<<<<<<<" in view.GetText()
    view.GotoLine(c.start + 1)
    u3k.run_command("git.accept_both")
    assert "line 4 ours\nline 4 theirs\n" in view.GetText()
    assert pump(lambda: not view.git_doc.conflicts)
    assert not view.MarkerGet(c.ours.start) & (ours | theirs)
    assert u3k.save_view(view, sync=True)
    assert pump(lambda: st.status is not None and not st.status.conflicted, timeout=10)
    assert pump(lambda: pane.files("staged") == ["a.txt"] and not pane.files("conflicts"))


def test_saving_a_conflict_without_markers_does_not_stage_it(u3k, repo: Path) -> None:
    # modified on our side, deleted on theirs: git leaves our file without markers; saving it
    # must not mark the conflict as resolved
    sh(repo, "checkout", "-q", "-b", "other")
    sh(repo, "rm", "-q", "a.txt")
    sh(repo, "commit", "-q", "-m", "delete")
    sh(repo, "checkout", "-q", "main")
    write(repo / "a.txt", TEXT + "ours\n")
    sh(repo, "commit", "-q", "-am", "ours")
    sh(repo, "merge", "other", check=False)
    started(u3k)
    path = repo / "a.txt"
    u3k.open_file(path)
    assert pump(lambda: u3k.find_view(path) is not None and u3k.find_view(path).git_doc)
    view = u3k.find_view(path)
    st = wait_status(u3k, repo, lambda s: bool(s.conflicted))
    view.AppendText("more\n")
    assert u3k.save_view(view, sync=True)
    u3k.app.git.refresh(st, delay=0)
    pump(lambda: False, timeout=1.0)
    assert st.status is not None and [e.path for e in st.status.conflicted] == ["a.txt"]


def test_command_log_lists_what_ran(u3k, repo: Path) -> None:
    open_doc(u3k, repo / "a.txt")
    log = u3k.app.git.runner.log
    assert pump(lambda: any("status" in r.command_line for r in log.entries()))
    u3k.run_command("git.show_commands")
    assert pump(lambda: u3k.palette is not None and u3k.palette.IsShown())
    items = u3k.palette.items
    assert items and all(it.text.removeprefix("✗ ").startswith("git ") for it in items)
    assert any(it.text.startswith("git status --porcelain=v2") for it in items)
    assert all(" ms · " in it.hint or it.hint == "running…" for it in items)
    assert all(it.detail and it.tooltip for it in items)
    assert all(it.alert == it.text.startswith("✗ ") for it in items)
    u3k.palette.dismiss()
    # a failed glab call inside WSL (recorded like the forge runner does): the command first,
    # marked; the error line and the place below; the full command on hover; the copy is
    # the command a user would type (never the wrapper or the environment passed)
    from untitled3000.core.wsl import wsl_command

    endpoint = "projects/acme%2Fpay/merge_requests?" + "&".join(f"k{i}=v{i}" for i in range(40))
    display = ("glab", "api", endpoint)
    argv = wsl_command("wsl.exe", "Ubuntu-22.04", "/home/me/work/pay", display, env={"T": "x1"})
    rec = log.start(
        argv, str(repo), write=False, display=display, wsl=("Ubuntu-22.04", "/home/me/work/pay")
    )
    log.finish(rec, "failed", duration=0.9, returncode=1, stderr="glab: 401 Unauthorized\n")
    u3k.run_command("git.show_commands")
    qp = u3k.palette
    assert pump(lambda: qp.IsShown() and qp.items[0].payload.id == rec.id)
    first = qp.items[0]
    assert first.text == f"✗ glab api '{endpoint}'" and first.alert
    assert first.detail == "glab: 401 Unauthorized · WSL Ubuntu-22.04 · /home/…/pay"
    assert "exit code 1" in first.tooltip and "T=x1" not in first.tooltip
    assert qp.two_line and qp.list.row_height() > qp.list._row_h
    qp.list.Refresh()
    qp.list.Update()  # draws the long row (ellipsized in the middle) and the detail line
    qp.list._set_tip(0)
    assert qp.list.GetToolTipText() == first.tooltip
    copied: list[str] = []
    import wx

    class Clip:
        def Open(self) -> bool:
            return True

        def SetData(self, data: wx.TextDataObject) -> None:
            copied.append(data.GetText())

        def Close(self) -> None:
            pass

    real = wx.TheClipboard
    wx.TheClipboard = Clip()
    try:
        qp._accept()
        assert pump(lambda: bool(copied))
    finally:
        wx.TheClipboard = real
    assert copied == [f"wsl.exe -d Ubuntu-22.04 --cd /home/me/work/pay glab api '{endpoint}'"]


def test_git_disabled_runs_nothing(u3k, repo: Path) -> None:
    from untitled3000.core.settings import parse_settings_object

    u3k.app.settings.set_layer("user", parse_settings_object({"git": {"enabled": False}}))
    assert pump(lambda: u3k.git.started, timeout=10)
    u3k.open_file(repo / "a.txt")
    assert pump(lambda: u3k.find_view(repo / "a.txt") is not None)
    pump(lambda: False, timeout=0.5)
    assert u3k.find_view(repo / "a.txt").git_doc is None
    assert u3k.app.git.repos == {}


def test_git_not_found_reports_once_and_turns_git_off(
    u3k, repo: Path, tmp_path: Path, monkeypatch
) -> None:
    from untitled3000.core.settings import parse_settings_object

    errors: list[str] = []
    monkeypatch.setattr(u3k.app, "show_error", errors.append)
    missing = str(tmp_path / "no-such-git.exe")
    u3k.app.settings.set_layer("user", parse_settings_object({"git": {"path": missing}}))
    assert pump(lambda: u3k.git.started, timeout=10)
    u3k.open_file(repo / "a.txt")
    assert pump(lambda: u3k.app.git.missing, timeout=10)
    assert len(errors) == 1 and "git executable not found" in errors[0]
    assert "git.path" in errors[0]
    u3k.open_file(repo / "src" / "b.txt")  # git is off now: no second message, nothing runs
    assert pump(lambda: u3k.find_view(repo / "src" / "b.txt") is not None)
    pump(lambda: False, timeout=0.3)
    assert len(errors) == 1
    assert u3k.find_view(repo / "a.txt").git_doc is None
    assert not u3k.app.git.enabled()
    # a working git.path turns everything on again
    u3k.app.settings.set_layer("user", parse_settings_object({"git": {"path": GIT}}))
    assert pump(lambda: not u3k.app.git.missing and u3k.app.git.enabled())
    write(repo / "c.txt", "c\n")
    sh(repo, "add", "c.txt")
    sh(repo, "commit", "-q", "-m", "c")
    open_doc(u3k, repo / "c.txt")  # tracked again: index text loaded, gutter computed
    assert len(errors) == 1


def _fast_fetch_timer(frame: Any, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The periodic fetch timer fires after 50 ms instead of minutes; returns the delays
    it was armed with."""
    dispatcher = frame.app.dispatcher
    real = dispatcher.call_later
    armed: list[float] = []

    def call_later(delay: float, fn: Any) -> Any:
        if getattr(fn, "__name__", "") == "_fetch_all":
            armed.append(delay)
            delay = 0.05
        return real(delay, fn)

    monkeypatch.setattr(dispatcher, "call_later", call_later)
    return armed


def test_periodic_fetch(u3k, repo: Path, tmp_path: Path, monkeypatch) -> None:
    from untitled3000.core.settings import parse_settings_object

    remote = tmp_path / "remote.git"
    sh(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    sh(repo, "remote", "add", "origin", str(remote))
    sh(repo, "push", "-q", "-u", "origin", "main")
    other = tmp_path / "other"
    sh(tmp_path, "clone", "-q", str(remote), str(other))
    write(other / "a.txt", TEXT + "from elsewhere\n")
    sh(other, "-c", "user.name=O", "-c", "user.email=o@o", "commit", "-q", "-am", "elsewhere")
    sh(other, "push", "-q")
    armed = _fast_fetch_timer(u3k, monkeypatch)
    errors: list[str] = []
    monkeypatch.setattr(u3k.app, "show_error", errors.append)
    open_doc(u3k, repo / "a.txt")  # (sets the user layer: the interval comes after it)
    st = state_of(u3k, repo)
    assert armed == []  # off by default
    u3k.app.settings.set_layer(
        "user",
        parse_settings_object({"git": {"status_debounce_ms": 20, "fetch_interval_minutes": 2}}),
    )
    # fetched in the background (nobody ran git.fetch), then armed again
    assert pump(lambda: st.status is not None and st.status.branch.behind == 1, timeout=15)
    assert pump(lambda: len(armed) >= 2, timeout=5)
    assert armed[:2] == [120.0, 120.0]
    # a failing periodic fetch stays quiet (log only, no error message)
    sh(repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    log = u3k.app.git.runner.log

    def fetches() -> int:
        return sum(r.command_line.startswith("git fetch") for r in log.entries())

    seen = fetches()
    assert pump(lambda: fetches() > seen + 1, timeout=15)
    assert errors == []
    # 0 = off: the timer is not armed again
    off = parse_settings_object({"git": {"fetch_interval_minutes": 0}})
    u3k.app.settings.set_layer("user", off)
    assert pump(lambda: u3k.app.git._fetch_timer is None)
    count = len(armed)
    pump(lambda: False, timeout=0.3)
    assert len(armed) == count and u3k.app.git._fetch_timer is None


def test_push_fetch_pull(u3k, repo: Path, tmp_path: Path) -> None:
    from untitled3000.ui.main_frame import SB_GIT

    remote = tmp_path / "remote.git"
    sh(tmp_path, "init", "-q", "--bare", "-b", "main", str(remote))
    sh(repo, "remote", "add", "origin", str(remote))
    open_doc(u3k, repo / "a.txt")
    st = wait_status(u3k, repo, lambda s: s.branch.head == "main")
    u3k.run_command("git.push")  # first push: sets the upstream
    assert pump(lambda: st.status.branch.upstream == "origin/main", timeout=15)
    # someone else pushes a commit
    other = tmp_path / "other"
    sh(tmp_path, "clone", "-q", str(remote), str(other))
    write(other / "a.txt", TEXT + "from elsewhere\n")
    sh(other, "-c", "user.name=O", "-c", "user.email=o@o", "commit", "-q", "-am", "elsewhere")
    sh(other, "push", "-q")
    u3k.run_command("git.fetch")
    assert pump(lambda: st.status.branch.behind == 1, timeout=15)
    assert pump(lambda: u3k.status.GetStatusText(SB_GIT) == "main ↓1")
    u3k.run_command("git.pull")
    assert pump(lambda: not st.status.branch.behind and st.busy is None, timeout=15)
    assert "from elsewhere" in (repo / "a.txt").read_text()


def test_cancel_running_operation(u3k, repo: Path) -> None:
    import asyncio

    open_doc(u3k, repo / "a.txt")
    st = wait_status(u3k, repo, lambda s: True)
    pane = show_pane(u3k, repo)
    hub = u3k.app.git
    hub.run(st, asyncio.sleep(30), label="Fetching…", cancellable=True)
    assert st.busy == "Fetching…"
    assert pump(lambda: pane.buttons["cancel"].IsShown())
    pane._on_button("cancel")
    assert st.busy is None and st.op_future is None
    assert pump(lambda: not pane.buttons["cancel"].IsShown())
