"""The Claude Code bridge in a real editor window, driven by a fake Claude Code client
(``tests/fake_claude.py``): lifecycle from the target registry, every tool against the
editor, the diff tab's Accept / Reject, notifications, a WSL target (fake distribution)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.fake_claude import FakeClaude, FakeEnvironment, json_of, text_of
from tests.ui.conftest import pump, wait_project
from untitled3000.core.claude_target import ClaudeTarget, make_target
from untitled3000.core.uris import path_to_uri
from untitled3000.core.wsl_env import WslNetwork
from untitled3000.services.claude_bridge.placement import DefaultPlacer, Placement


@pytest.fixture
def project(u3k: Any, tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_bytes(
        "def hello():\n    return 'zażółć'\n\n\nprint(hello())\n".encode()
    )
    u3k.open_folder(root, restore=False)
    wait_project(u3k)
    return u3k.project_root


def registry(frame: Any) -> Any:  # TargetRegistry (Any: tests read optional fields)
    return frame.ext.get("claude_targets")


def service(frame: Any) -> Any:
    return frame.ext.get("claude_bridge")


@pytest.fixture
def claude(u3k: Any, project: Path) -> Iterator[tuple[FakeClaude, ClaudeTarget]]:
    """A Claude Code target of the project and a connected, initialized fake client."""
    t = make_target(project, "term-1")
    registry(u3k).add(t)
    current = registry(u3k).get("term-1")
    assert current is not None and current.bridge is not None
    c = FakeClaude()
    c.connect(current.bridge.port, current.bridge.auth_token)
    c.initialize()
    assert pump(lambda: service(u3k).connected_here())
    yield c, current
    c.close()


def call(c: FakeClaude, tool: str, args: dict[str, Any] | None = None, timeout: float = 5) -> Any:
    fut = c.call_async(tool, args)
    assert pump(fut.done, timeout), f"{tool} not answered"
    return fut.result()


def app_py(project: Path) -> Path:
    return project / "src" / "app.py"


def open_view(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path) is not None)
    return frame.find_view(path)


# -- lifecycle ------------------------------------------------------------------------------
def test_bridge_follows_the_targets(u3k: Any, project: Path, tmp_path: Path) -> None:
    reg = registry(u3k)
    t = make_target(project, "term-1")
    reg.add(t)
    cur = reg.get("term-1")
    assert cur is not None and cur.bridge is not None  # completed inside add()
    lock = cur.lock_file
    assert lock is not None
    assert lock == tmp_path / "claude-home" / ".claude" / "ide" / f"{cur.bridge.port}.lock"
    assert pump(lock.exists)
    content = json.loads(lock.read_text(encoding="utf-8"))
    assert content["workspaceFolders"] == [str(project)]
    assert content["authToken"] == cur.bridge.auth_token
    assert cur.bridge.bind_host == "127.0.0.1"
    from untitled3000.core.claude_target import bridge_env

    assert bridge_env(cur) == {
        "CLAUDE_CODE_SSE_PORT": str(cur.bridge.port),
        "ENABLE_IDE_INTEGRATION": "true",
    }
    st = u3k.ext.status
    assert st.text("claude") == "Claude: waiting"
    # a second terminal of the project shares the bridge (its token), with its own
    # endpoint: port + lock file — its connection says which Claude Code it is
    reg.add(make_target(project, "term-2"))
    second = reg.get("term-2")
    assert second is not None and second.bridge is not None
    assert second.bridge.port != cur.bridge.port
    assert second.bridge.auth_token == cur.bridge.auth_token
    assert len(service(u3k).bridges) == 1
    lock2 = second.lock_file
    assert lock2 is not None and pump(lock2.exists)
    c = FakeClaude()
    try:
        c.connect(cur.bridge.port, cur.bridge.auth_token)
        c.initialize()
        assert pump(lambda: st.text("claude") == "Claude: connected")
        assert u3k.context_keys()["claude_connected"] is True
        report = service(u3k).status_report()
        assert "connected: claude-code 2.1.332, pid 4242" in report
        assert "terminal term-1: Claude Code · config: default (~/.claude)" in report
        reg.remove("term-1")
        assert pump(lambda: not lock.exists())  # term-1's endpoint closes with it
        assert pump(lambda: c.closed)
        assert lock2.exists()  # term-2 still uses its own
        reg.remove("term-2")
        assert pump(lambda: not lock2.exists())
        assert st.text("claude") == ""
        assert not service(u3k).bridges
    finally:
        c.close()


def test_window_close_removes_the_lock_file(u3k: Any, project: Path) -> None:
    registry(u3k).add(make_target(project, "t"))
    cur = registry(u3k).get("t")
    assert cur is not None and cur.lock_file is not None
    lock = cur.lock_file
    assert pump(lock.exists)
    u3k.Close(force=True)
    assert pump(lambda: not lock.exists())


def test_restart_keeps_port_and_token(u3k: Any, claude: Any) -> None:
    c, t = claude
    svc = service(u3k)
    svc.restart_bridge()
    assert pump(lambda: c.closed)
    assert pump(lambda: svc.current_bridge() is not None and svc.current_bridge().endpoints)
    cur = registry(u3k).get(t.terminal_id)
    assert cur is not None and cur.bridge is not None
    assert (cur.bridge.port, cur.bridge.auth_token) == (t.bridge.port, t.bridge.auth_token)
    assert cur.lock_file is not None and pump(cur.lock_file.exists)
    again = FakeClaude()
    try:
        again.connect(cur.bridge.port, cur.bridge.auth_token)
        again.initialize()
        assert pump(svc.connected_here)
    finally:
        again.close()


# -- tools ----------------------------------------------------------------------------------
def test_open_file_with_lines_text_and_details(u3k: Any, project: Path, claude: Any) -> None:
    c, _t = claude
    path = app_py(project)
    r = call(c, "openFile", {"filePath": str(path), "startLine": 1, "endLine": 2})
    assert text_of(r) == "Opened file and selected lines 1 to 2"
    view = u3k.find_view(path)
    assert view is not None and u3k.active_view() is view
    assert view.GetSelectedText() == "def hello():\n    return 'zażółć'"
    r = call(c, "openFile", {"filePath": "src/app.py", "startText": "return", "endText": "ć'"})
    assert view.GetSelectedText() == "return 'zażółć'"
    assert "selected text from" in text_of(r)
    r = call(c, "openFile", {"filePath": str(path), "startText": "nothing here"})
    assert "not found" in text_of(r)
    r = call(c, "openFile", {"filePath": str(path), "makeFrontmost": False})
    assert json_of(r) == {
        "success": True,
        "filePath": str(path),
        "languageId": "python",
        "lineCount": 6,
    }
    err = call(c, "openFile", {"filePath": str(project / "missing.py")})["error"]
    assert "not found" in err["message"]


def test_selection_tools_and_selection_changed(u3k: Any, project: Path, claude: Any) -> None:
    c, _t = claude
    path = app_py(project)
    view = open_view(u3k, path)
    start = view.PositionFromLine(1) + 4
    view.SetSelection(start, view.GetLineEndPosition(1))
    want = {
        "text": "return 'zażółć'",
        "filePath": str(path),
        "fileUrl": path_to_uri(path),
        "selection": {
            "start": {"line": 1, "character": 4},
            "end": {"line": 1, "character": 19},  # UTF-16 units, not UTF-8 bytes
            "isEmpty": False,
        },
    }
    found: list[dict[str, Any]] = []

    def got() -> bool:
        found.extend(
            m["params"] for m in c.drain_notifications() if m["method"] == "selection_changed"
        )
        return any(p["text"] == want["text"] for p in found)

    assert pump(got)
    assert [p for p in found if p["text"] == want["text"]][-1] == want
    assert json_of(call(c, "getCurrentSelection")) == {"success": True, **want}
    assert json_of(call(c, "getLatestSelection")) == {"success": True, **want}
    editors = json_of(call(c, "getOpenEditors"))["tabs"]
    (tab,) = [e for e in editors if e["fileName"] == str(path)]
    assert tab["isActive"] and not tab["isDirty"] and tab["languageId"] == "python"
    assert tab["selection"]["start"] == {"line": 1, "character": 4}
    folders = json_of(call(c, "getWorkspaceFolders"))
    assert folders["folders"] == [
        {"name": project.name, "uri": path_to_uri(project), "path": str(project)}
    ]
    assert folders["rootPath"] == str(project)


def test_no_active_editor(u3k: Any, claude: Any) -> None:
    c, _t = claude
    r = json_of(call(c, "getCurrentSelection"))
    assert r == {"success": False, "message": "No active editor found"}
    r = json_of(call(c, "getLatestSelection"))
    assert r == {"success": False, "message": "No selection available"}


def test_dirty_check_and_save(u3k: Any, project: Path, claude: Any) -> None:
    c, _t = claude
    path = app_py(project)
    view = open_view(u3k, path)
    r = json_of(call(c, "checkDocumentDirty", {"filePath": str(path)}))
    assert r == {"success": True, "filePath": str(path), "isDirty": False, "isUntitled": False}
    view.AppendText("# more\n")
    assert json_of(call(c, "checkDocumentDirty", {"filePath": str(path)}))["isDirty"] is True
    r = json_of(call(c, "saveDocument", {"filePath": str(path)}))
    assert r["saved"] is True and r["success"] is True
    assert path.read_text(encoding="utf-8").endswith("# more\n")
    assert not view.dirty
    r = json_of(call(c, "saveDocument", {"filePath": str(path)}))
    assert r["saved"] is False
    other = str(project / "other.py")
    assert json_of(call(c, "checkDocumentDirty", {"filePath": other})) == {
        "success": False,
        "message": f"Document not open: {other}",
    }


def test_diagnostics_from_the_lsp_store(u3k: Any, project: Path, claude: Any) -> None:
    c, _t = claude
    path = app_py(project)
    open_view(u3k, path)
    store = u3k.lsp.hub.project(project).store
    uri = path_to_uri(path)
    store.set(
        uri,
        "pyright",
        [
            {
                "range": {
                    "start": {"line": 1, "character": 11},
                    "end": {"line": 1, "character": 19},
                },
                "message": "bad",
                "severity": 2,
                "source": "pyright",
                "code": "X1",
            }
        ],
    )
    files = json_of(call(c, "getDiagnostics"))
    assert files == [
        {
            "uri": uri,
            "diagnostics": [
                {
                    "message": "bad",
                    "severity": "Warning",
                    # UTF-8 bytes (19 is inside "ł": rounded down) → UTF-16 units
                    "range": {
                        "start": {"line": 1, "character": 11},
                        "end": {"line": 1, "character": 16},
                    },
                    "source": "pyright",
                    "code": "X1",
                }
            ],
        }
    ]
    assert json_of(call(c, "getDiagnostics", {"uri": uri})) == files
    other = path_to_uri(project / "none.py")
    assert json_of(call(c, "getDiagnostics", {"uri": other})) == []


# -- openDiff -------------------------------------------------------------------------------
def diff_args(path: Path, text: str, tab: str = "✻ [Claude Code] app.py (1a2b3c) ⧉") -> dict:
    return {
        "old_file_path": str(path),
        "new_file_path": str(path),
        "new_file_contents": text,
        "tab_name": tab,
    }


NEW = "def hello():\n    return 'hi'\n\n\nprint(hello())\n"


def wait_diff(frame: Any) -> Any:
    assert pump(lambda: service(frame).active_diff() is not None)
    return service(frame).active_diff()


def test_open_diff_accept(u3k: Any, project: Path, claude: Any) -> None:
    c, _t = claude
    path = app_py(project)
    view = open_view(u3k, path)
    fut = c.call_async("openDiff", diff_args(path, NEW))
    page = wait_diff(u3k)
    assert u3k.context_keys()["claude_diff_focus"] is True
    text = page.view.GetText()
    assert "-    return 'zażółć'\n+    return 'hi'\n" in text
    assert page.view.GetReadOnly()
    assert not fut.done()  # waits for the user
    assert u3k.views() == [view]  # the diff tab is not an editor tab (never in the session)
    service(u3k).accept_active_diff()
    assert pump(fut.done)
    r = fut.result()
    assert text_of(r) == "FILE_SAVED" and text_of(r, 1) == NEW
    assert service(u3k).active_diff() is None
    assert pump(lambda: not page)  # the tab closed
    # Claude Code writes the file itself; the clean tab reloads through the watcher
    path.write_bytes(NEW.encode("utf-8"))
    assert pump(lambda: view.GetText() == NEW, timeout=5)
    assert not view.dirty


def test_accepted_but_not_written_lands_in_the_buffer(
    u3k: Any, project: Path, claude: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from untitled3000.ui.bridge import diff

    monkeypatch.setattr(diff, "VERIFY_AFTER", (0.05, 0.1))
    c, _t = claude
    path = app_py(project)
    view = open_view(u3k, path)
    fut = c.call_async("openDiff", diff_args(path, NEW))
    wait_diff(u3k)
    service(u3k).accept_active_diff()
    assert pump(fut.done)
    # nobody writes the file: the accepted text is put into the tab, unsaved and undoable
    assert pump(lambda: view.GetText() == NEW)
    assert view.dirty
    view.Undo()
    assert view.GetText() != NEW


def test_open_diff_reject_and_close(u3k: Any, project: Path, claude: Any) -> None:
    c, _t = claude
    path = app_py(project)
    before = path.read_text(encoding="utf-8")
    fut = c.call_async("openDiff", diff_args(path, NEW, "one"))
    wait_diff(u3k)
    service(u3k).reject_active_diff()
    assert pump(fut.done)
    r = fut.result()
    assert text_of(r) == "DIFF_REJECTED" and text_of(r, 1) == "one"
    assert path.read_text(encoding="utf-8") == before
    # closing the tab rejects too
    fut = c.call_async("openDiff", diff_args(path, NEW, "two"))
    page = wait_diff(u3k)
    u3k._close_tab_page(page)
    assert pump(fut.done)
    assert text_of(fut.result()) == "DIFF_REJECTED"
    # close_tab from Claude Code closes it by name
    fut = c.call_async("openDiff", diff_args(path, NEW, "three"))
    wait_diff(u3k)
    assert text_of(call(c, "close_tab", {"tab_name": "three"})) == "TAB_CLOSED"
    assert pump(fut.done) and text_of(fut.result()) == "DIFF_REJECTED"
    assert service(u3k).active_diff() is None
    # closeAllDiffTabs counts what it closed
    f1 = c.call_async("openDiff", diff_args(path, NEW, "a"))
    wait_diff(u3k)
    new_file = project / "src" / "new.py"
    f2 = c.call_async("openDiff", diff_args(new_file, "x = 1\n", "b"))
    assert pump(lambda: len(service(u3k).diffs.pages()) == 2)
    assert "create new.py" in service(u3k).active_diff().title.GetLabel()
    assert text_of(call(c, "closeAllDiffTabs")) == "CLOSED_2_DIFF_TABS"
    assert pump(lambda: f1.done() and f2.done())
    assert not new_file.exists()


def test_same_tab_name_replaces_the_diff(u3k: Any, project: Path, claude: Any) -> None:
    c, _t = claude
    path = app_py(project)
    f1 = c.call_async("openDiff", diff_args(path, NEW, "same"))
    wait_diff(u3k)
    f2 = c.call_async("openDiff", diff_args(path, NEW.replace("hi", "yo"), "same"))
    assert pump(f1.done)
    assert text_of(f1.result()) == "DIFF_REJECTED"
    assert pump(
        lambda: (
            len(service(u3k).diffs.pages()) == 1
            and "yo" in service(u3k).active_diff().view.GetText()
        )
    )
    service(u3k).accept_active_diff()
    assert pump(f2.done) and "yo" in text_of(f2.result(), 1)


def test_disconnect_closes_pending_diffs(u3k: Any, project: Path, claude: Any) -> None:
    c, _t = claude
    c.call_async("openDiff", diff_args(app_py(project), NEW))
    page = wait_diff(u3k)
    c.close()
    assert pump(lambda: not page)
    assert service(u3k).active_diff() is None


# -- at-mentions ----------------------------------------------------------------------------
def test_at_mention_is_queued_until_claude_connects(u3k: Any, project: Path) -> None:
    reg = registry(u3k)
    reg.add(make_target(project, "t"))
    cur = reg.get("t")
    assert cur is not None and cur.bridge is not None
    svc = service(u3k)
    assert svc.at_mention(cur, app_py(project), 3, 7) == "queued"
    c = FakeClaude()
    try:
        c.connect(cur.bridge.port, cur.bridge.auth_token)
        c.initialize()
        got: list[Any] = []
        assert pump(
            lambda: (
                got.extend(m for m in c.drain_notifications() if m["method"] == "at_mentioned")
                or bool(got)
            )
        )
        assert got[0]["params"] == {"filePath": str(app_py(project)), "lineStart": 3, "lineEnd": 7}
        assert svc.at_mention(cur, app_py(project)) == "sent"
        assert c.next_notification("at_mentioned")["params"] == {"filePath": str(app_py(project))}
    finally:
        c.close()
    other = make_target(project, "not-registered")
    assert svc.at_mention(other, app_py(project)) == "no_bridge"


def _selections(c: FakeClaude) -> list[dict[str, Any]]:
    return [m["params"] for m in c.drain_notifications() if m["method"] == "selection_changed"]


def test_two_claude_codes_get_only_what_is_meant_for_them(u3k: Any, project: Path) -> None:
    """Two Claude Code terminals in one project: the selection goes to the active one only
    (claude.broadcast_selection: to both), an at-mention to its own target only."""
    from untitled3000.core.settings import parse_settings_object

    reg = registry(u3k)
    reg.add(make_target(project, "t1"))
    reg.add(make_target(project, "t2"))
    a, b = reg.get("t1"), reg.get("t2")
    assert a is not None and b is not None and a.bridge and b.bridge
    c1, c2 = FakeClaude(), FakeClaude()
    try:
        c1.connect(a.bridge.port, a.bridge.auth_token)
        c1.initialize()
        c2.connect(b.bridge.port, b.bridge.auth_token)
        c2.initialize()
        assert pump(lambda: len(service(u3k).current_bridge().clients()) == 2)
        reg.set_active("t1")
        view = open_view(u3k, app_py(project))
        view.SetSelection(0, 5)
        got1: list[dict[str, Any]] = []
        assert pump(lambda: got1.extend(_selections(c1)) or any(p["text"] == "def h" for p in got1))
        pump(lambda: False, timeout=0.5)
        assert not any(p["text"] == "def h" for p in _selections(c2))
        # the other terminal becomes active (focused): it gets the current selection
        reg.set_active("t2")
        got2: list[dict[str, Any]] = []
        assert pump(lambda: got2.extend(_selections(c2)) or any(p["text"] == "def h" for p in got2))
        _selections(c1)
        view.SetSelection(0, 3)
        assert pump(lambda: got2.extend(_selections(c2)) or any(p["text"] == "def" for p in got2))
        pump(lambda: False, timeout=0.5)
        assert not any(p["text"] == "def" for p in _selections(c1))
        # at-mentions go to their own target's Claude Code
        assert service(u3k).at_mention(a, app_py(project), 0, 0) == "sent"
        assert c1.next_notification("at_mentioned")["params"]["lineStart"] == 0
        pump(lambda: False, timeout=0.3)
        assert not [m for m in c2.drain_notifications() if m["method"] == "at_mentioned"]
        # broadcast: both
        u3k.app.settings.set_layer(
            "user", parse_settings_object({"claude": {"broadcast_selection": True}})
        )
        view.SetSelection(0, 2)
        assert pump(lambda: any(p["text"] == "de" for p in _selections(c1)))
        assert pump(lambda: got2.extend(_selections(c2)) or any(p["text"] == "de" for p in got2))
    finally:
        c1.close()
        c2.close()


def test_claude_code_closes_the_diff_tab_after_every_answer(
    u3k: Any, project: Path, claude: Any
) -> None:
    """Claude Code 2.1.332 calls close_tab(tab_name) after every openDiff answer (accepted,
    rejected or closed): the tab is gone by then, close_tab still answers TAB_CLOSED."""
    c, _t = claude
    name = "✻ [Claude Code] app.py (a1b2c3) ⧉"  # its tab name format
    fut = c.call_async("openDiff", diff_args(app_py(project), NEW, name))
    wait_diff(u3k)
    service(u3k).accept_active_diff()
    assert pump(fut.done) and text_of(fut.result()) == "FILE_SAVED"
    assert text_of(call(c, "close_tab", {"tab_name": name})) == "TAB_CLOSED"
    assert service(u3k).active_diff() is None


# -- WSL ------------------------------------------------------------------------------------
WSL_ROOT = "\\\\wsl.localhost\\FakeDistro\\home\\me\\proj"


def wsl_service(frame: Any, net: WslNetwork) -> tuple[Any, FakeEnvironment]:
    """The bridge service with a fake WSL detection (lock files: U3K_CLAUDE_HOME, tmp)."""
    env = FakeEnvironment(net)
    svc = service(frame)
    svc.placer = DefaultPlacer(environment=env)  # type: ignore[arg-type]
    return svc, env


def test_wsl_target_with_a_fake_distro(u3k: Any) -> None:
    svc, env = wsl_service(u3k, WslNetwork("FakeDistro", home="/home/me", mode="mirrored"))
    reg = registry(u3k)
    t = make_target(WSL_ROOT, "w1", is_windows=True)
    reg.add(t)
    assert reg.get("w1").bridge is None  # the distribution is detected first (async)
    assert pump(lambda: reg.get("w1").bridge is not None)
    assert env.detected == [("FakeDistro", True)]
    cur = reg.get("w1")
    assert cur is not None and cur.bridge is not None and cur.lock_file is not None
    assert "wsl" in cur.lock_file.parts and "FakeDistro" in cur.lock_file.parts
    assert pump(cur.lock_file.exists)
    assert json.loads(cur.lock_file.read_text(encoding="utf-8"))["workspaceFolders"] == [
        "/home/me/proj"
    ]
    # a second target in the same distribution: placed synchronously (cached probe)
    reg.add(make_target(WSL_ROOT, "w2", is_windows=True))
    assert reg.get("w2").bridge is not None
    c = FakeClaude()
    try:
        c.connect(cur.bridge.port, cur.bridge.auth_token)
        c.initialize()
        folders = json_of(call(c, "getWorkspaceFolders"))
        assert folders["rootPath"] == "/home/me/proj"
        assert folders["folders"][0]["uri"] == "file:///home/me/proj"
        # the project is not the one shown: opening a file is reported, not done
        r = call(c, "openFile", {"filePath": "/home/me/proj/a.py"})
        assert "background" in text_of(r)
        assert svc.at_mention(cur, WSL_ROOT + "\\src\\x.py", 0, 1) == "sent"
        m = c.next_notification("at_mentioned")
        assert m["params"]["filePath"] == "/home/me/proj/src/x.py"
    finally:
        c.close()
    reg.remove("w1")
    reg.remove("w2")
    lock = cur.lock_file
    assert pump(lambda: not lock.exists())


def test_unreachable_wsl_target_is_reported(u3k: Any) -> None:
    svc, _env = wsl_service(u3k, WslNetwork("FakeDistro", home="/home/me", mode="none"))
    registry(u3k).add(make_target(WSL_ROOT, "w", is_windows=True))
    assert pump(lambda: "w" in svc.failures)
    assert "no networking" in svc.failures["w"]
    assert registry(u3k).get("w").bridge is None
    assert "cannot reach the editor" in svc.status_report()


def test_firewall_blocking_a_nat_bridge_is_explained(
    u3k: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After binding the NAT host address the bridge connects to it from inside the
    distribution; a timeout = the Windows firewall (simulated on loopback: no prompt)."""
    from untitled3000.services import wsl_env

    asked: list[tuple[str, str, int]] = []

    async def probe(distro: str, host: str, port: int, *, timeout: float = 2.0) -> str:
        asked.append((distro, host, port))
        return "timeout"

    monkeypatch.setattr(wsl_env.ENVIRONMENT, "probe_from_distro", probe)
    t = make_target(WSL_ROOT, "w", is_windows=True)

    class NatPlacer:
        def place_now(self, target: Any) -> Placement:
            return Placement(
                "wsl:FakeDistro",
                "127.0.0.1",
                "127.0.0.1",
                tmp_path / "ide",
                target.mapper,
                check_from="FakeDistro",
            )

        async def place(self, target: Any) -> Placement:
            return self.place_now(target)

    svc = service(u3k)
    svc.placer = NatPlacer()
    registry(u3k).add(t)
    cur = registry(u3k).get("w")
    assert cur.bridge is not None
    assert pump(lambda: bool(svc.blocked))
    assert asked == [("FakeDistro", "127.0.0.1", cur.bridge.port)]
    report = svc.status_report()
    assert "Windows firewall" in report and "networkingMode=mirrored" in report
    registry(u3k).remove("w")
    assert not svc.blocked


class FakeTerminal:
    """The terminal's launch hooks (``TerminalManager.add_launch_hook``)."""

    def __init__(self) -> None:
        self.hooks: list[Any] = []

    def add_launch_hook(self, hook: Any) -> None:
        self.hooks.append(hook)

    def launch(self, reg: Any, target: ClaudeTarget) -> list[Any]:
        """Like the terminal: add the target, run the hooks; the spawn waits for proceed()."""
        reg.add(target)
        spawned: list[Any] = []
        for hook in self.hooks:
            hook(target, lambda: spawned.append(reg.get(target.terminal_id)))
        return spawned


def test_terminal_launch_waits_for_the_bridge(u3k: Any, project: Path) -> None:
    term = FakeTerminal()
    u3k.ext._services.pop("terminal", None)  # the real terminal subsystem provides one
    u3k.ext.provide("terminal", term)
    svc = service(u3k)
    svc._hooked = False  # it hooked the real terminal at install; hook the fake instead
    svc.hook_terminal()
    assert term.hooks == [svc.launch_hook]
    reg = registry(u3k)
    # local target: completed inside add(), the spawn proceeds at once with the bridge
    spawned = term.launch(reg, make_target(project, "t1"))
    assert len(spawned) == 1 and spawned[0].bridge is not None
    # WSL target: the spawn waits for the (asynchronous) detection
    fake: Any = FakeEnvironment(WslNetwork("FakeDistro", home="/home/me", mode="mirrored"))
    svc.placer = DefaultPlacer(environment=fake)
    spawned = term.launch(reg, make_target(WSL_ROOT, "w1", is_windows=True))
    assert spawned == []
    assert pump(lambda: bool(spawned))
    assert spawned[0].bridge is not None
    from untitled3000.core.claude_target import bridge_env

    assert bridge_env(spawned[0])["CLAUDE_CODE_IDE_HOST_OVERRIDE"] == "127.0.0.1"
    # unreachable: the spawn proceeds without a bridge
    fake = FakeEnvironment(WslNetwork("Other", home="/home/me", mode="none"))
    svc.placer = DefaultPlacer(environment=fake)
    spawned = term.launch(reg, make_target("\\\\wsl.localhost\\Other\\p", "w2", is_windows=True))
    assert pump(lambda: bool(spawned))
    assert spawned[0].bridge is None
