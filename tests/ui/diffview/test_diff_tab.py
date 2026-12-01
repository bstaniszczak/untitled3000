"""The diff tab in a real window (GUI, CI): ``git.diff_file`` → a ``DiffTab`` with the diff
page, staging a line from the page, refresh, the layout toggle, the keys' commands, the
Changes pane, closing, and the text fallback. Real temporary repositories with an isolated
git config (``tests/ui/test_git_ui.py``'s helpers)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.services.git.git_helpers import commit_all, init_repo, isolated_env
from tests.ui.conftest import pump
from tests.ui.test_git_ui import TEXT, open_doc, sh, show_pane, started, write

pytestmark = pytest.mark.needs_webview


@pytest.fixture(autouse=True)
def _git_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the user's git config (signing, hooks, credential helpers) out of the tests."""
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not found on PATH")
    cfg = tmp_path / "gitcfg"
    cfg.mkdir()
    for k, v in isolated_env(cfg).items():
        monkeypatch.setenv(k, v)
    for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = init_repo(tmp_path / "repo")
    write(root / "a.txt", TEXT)
    commit_all(root, "first commit")
    return root.resolve()


class Probe:
    """Reads the tab's page: page messages are recorded, ``value(expr)`` evaluates a
    JavaScript expression in the page (answered with ``u3k.post``)."""

    def __init__(self, tab: Any) -> None:
        self.tab = tab
        self.got: list[dict[str, Any]] = []
        self.n = 0
        page = tab.page
        original = page.on_event

        def event(msg: Any) -> None:
            if msg.type == "message" and isinstance(msg.data, dict):
                self.got.append(msg.data)
            original(msg)

        page.on_event = event

    def value(self, expr: str, timeout: float = 15) -> Any:
        from untitled3000.ui import webview as shared

        self.n += 1
        n = self.n
        shared.run_script(
            self.tab.page.web,
            "(function () { var v; try { v = (function () { return " + expr + "; })(); }"
            " catch (e) { v = {error: String(e)}; }"
            f" u3k.post({{probe: {n}, value: v === undefined ? null : v}}); }})();",
        )
        assert pump(lambda: any(m.get("probe") == n for m in self.got), timeout), expr
        return next(m["value"] for m in self.got if m.get("probe") == n)

    def until(self, expr: str, check: Callable[[Any], bool], timeout: float = 20) -> Any:
        deadline = time.monotonic() + timeout
        value = None
        while time.monotonic() < deadline:
            value = self.value(expr)
            if check(value):
                return value
            pump(lambda: False, timeout=0.05)
        raise AssertionError(f"{expr}: {value!r}")

    def stats(self) -> dict[str, Any]:
        return self.value("window.diffview ? diffview.stats() : null")

    def post(self, msg: dict[str, Any]) -> None:
        """A message as if the page sent it (``u3k.post`` inside the page)."""
        from untitled3000.ui import webview as shared

        shared.run_script(self.tab.page.web, f"u3k.post({json.dumps(msg)});")


def diff_tab(frame: Any) -> Any:
    from untitled3000.ui import diffview

    assert pump(lambda: diffview.active_tab(frame) is not None, timeout=10)
    tab: Any = diffview.active_tab(frame)
    assert pump(lambda: tab.page.ready and tab.controller.inits >= 1, timeout=30)
    return tab


def loaded(probe: Probe, inits: int = 1) -> dict[str, Any]:
    return probe.until(
        "window.diffview ? diffview.stats() : null",
        lambda s: s is not None and s["loaded"] and s["inits"] >= inits,
    )


def staged(root: Path, rel: str) -> str:
    return sh(root, "show", f":{rel}")


def test_diff_file_opens_the_diff_tab_and_stages_a_line(u3k: Any, repo: Path) -> None:
    write(repo / "a.txt", TEXT.replace("line 5\n", "line five\n").replace("line 15\n", "x\n"))
    view = open_doc(u3k, repo / "a.txt")
    u3k.focus_view(view)
    u3k.run_command("git.diff_file")
    tab = diff_tab(u3k)
    nb = u3k.notebook
    assert nb.GetPageText(nb.GetPageIndex(tab)) == "DIFF: a.txt"
    assert "a.txt" in nb.GetPageToolTip(nb.GetPageIndex(tab))
    probe = Probe(tab)
    stats = loaded(probe)
    assert stats["rows"] == 22 and stats["layout"] == "unified"
    assert u3k.active_view() is None  # not an editor tab
    # the same file again: the same tab
    from untitled3000.ui import diffview

    u3k.focus_view(view)
    u3k.run_command("git.diff_file")
    assert pump(lambda: diffview.active_tab(u3k) is tab)
    assert len(diffview.tabs(u3k)) == 1
    # stage the "line 5" → "line five" pair from the page
    doc = tab.controller.doc
    rows = [
        i
        for i, r in enumerate(doc.rows)
        if (r.kind, r.text) in (("-", "line 5"), ("+", "line five"))
    ]
    before = tab.controller.inits
    probe.post({"op": "stage", "req": 41, "rows": rows})
    assert pump(lambda: "line five" in staged(repo, "a.txt"), timeout=15)
    assert "line 15\n" in staged(repo, "a.txt")
    assert pump(lambda: tab.controller.inits > before, 15)  # refreshed after staging
    assert pump(
        lambda: all(r.text != "line five" or r.kind == " " for r in tab.controller.doc.rows), 15
    )


def test_layout_nav_and_commands(u3k: Any, repo: Path) -> None:
    write(repo / "a.txt", TEXT.replace("line 2\n", "two\n").replace("line 18\n", "eighteen\n"))
    view = open_doc(u3k, repo / "a.txt")
    u3k.focus_view(view)
    u3k.run_command("git.diff_file")
    tab = diff_tab(u3k)
    probe = Probe(tab)
    loaded(probe)
    u3k.run_command("diff.toggle_layout")
    probe.until("diffview.stats().layout", lambda v: v == "split")
    assert tab.controller.layout == "split"
    u3k.run_command("diff.next_change")
    assert pump(lambda: u3k.status.GetStatusText(0).startswith("Change 1 of 2"), timeout=10)
    u3k.run_command("diff.next_change")
    assert pump(lambda: u3k.status.GetStatusText(0).startswith("Change 2 of 2"), timeout=10)
    u3k.run_command("diff.toggle_ignore_whitespace")
    assert pump(lambda: tab.controller.ignore_whitespace and tab.controller.caps["lines"] is False)
    u3k.run_command("diff.as_text")
    assert pump(lambda: u3k.active_view() is not None, timeout=10)
    text = u3k.active_view().GetText()
    assert "+two" in text and u3k.active_view().buffer.syntax == "diff"


def test_keys_resolve_to_diff_commands_while_the_page_has_focus(u3k: Any, repo: Path) -> None:
    write(repo / "a.txt", TEXT.replace("line 2\n", "two\n"))
    view = open_doc(u3k, repo / "a.txt")
    u3k.focus_view(view)
    u3k.run_command("git.diff_file")
    diff_tab(u3k)
    keys = {**u3k.context_keys(), "diff_focus": True, "editor_focus": False}
    expect = {
        ("alt+f5",): "diff.next_change",
        ("alt+shift+f5",): "diff.prev_change",
        ("ctrl+k", "ctrl+s"): "diff.stage_selection",
        ("ctrl+k", "ctrl+shift+s"): "diff.unstage_selection",
        ("ctrl+k", "ctrl+z"): "diff.discard_selection",
        ("f12",): "diff.open_in_editor",
    }
    for seq, command in expect.items():
        res = None
        for k in seq:
            res = u3k.resolver.feed(k, keys)
        assert res is not None and res.binding is not None and res.binding.command == command
    from untitled3000.ui.webview.keys import editor_keys_for

    handed = set(editor_keys_for(u3k.app))
    assert {"alt+f5", "alt+shift+f5", "ctrl+k", "f12"} <= handed


def test_refresh_after_save_and_close(u3k: Any, repo: Path) -> None:
    write(repo / "a.txt", TEXT.replace("line 2\n", "two\n"))
    view = open_doc(u3k, repo / "a.txt")
    u3k.focus_view(view)
    u3k.run_command("git.diff_file")
    tab = diff_tab(u3k)
    loads = tab.controller.loads
    view.SetText(TEXT)  # back to the committed text, saved from the editor
    u3k.save_view(view)
    assert pump(lambda: tab.controller.loads > loads and not tab.controller.doc.rows, 15)
    nb = u3k.notebook
    nb.SetSelection(nb.GetPageIndex(tab))
    u3k.run_command("file.close")
    from untitled3000.ui import diffview

    assert pump(lambda: not diffview.tabs(u3k), timeout=5)


def test_changes_pane_double_click_opens_the_diff_tab(u3k: Any, repo: Path) -> None:
    write(repo / "a.txt", TEXT.replace("line 2\n", "two\n"))
    write(repo / "new.txt", "brand new\n")
    open_doc(u3k, repo / "a.txt")
    pane = show_pane(u3k, repo)
    assert pump(lambda: pane.file_item("changes", "a.txt") is not None, timeout=10)
    pane.activate(pane.file_item("changes", "a.txt"), diff=True)
    tab = diff_tab(u3k)
    assert tab.controller.source.kind == "working"
    assert pump(lambda: pane.file_item("untracked", "new.txt") is not None, timeout=10)
    pane.activate(pane.file_item("untracked", "new.txt"), diff=True)
    from untitled3000.ui import diffview

    assert pump(
        lambda: (
            (t := diffview.active_tab(u3k)) is not None and t.controller.source.kind == "untracked"
        ),
        timeout=10,
    )
    assert len(diffview.tabs(u3k)) == 2


def test_web_view_off_opens_text_tabs(u3k: Any, repo: Path) -> None:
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
    assert u3k.active_view().buffer.display_name == "a.txt (diff)"
    started(u3k)
