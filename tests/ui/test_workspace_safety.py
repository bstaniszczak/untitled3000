"""Tabs and unsaved text across project switches and closing (review items D-20, D-21,
D-25, D-26)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.ui.conftest import pump, wait_project
from untitled3000.core.events import BufferClosed
from untitled3000.core.session import SessionStore
from untitled3000.core.settings import parse_settings_object


def _settings(frame: Any, values: dict[str, Any]) -> None:
    frame.app.settings.set_layer("user", parse_settings_object(values))


def _open(frame: Any, path: Path) -> Any:
    frame.open_file(path)
    assert pump(lambda: frame.find_view(path) is not None)
    return frame.find_view(path)


def _projects(tmp_path: Path, *names: str) -> list[Path]:
    out = []
    for n in names:
        (tmp_path / n).mkdir()
        (tmp_path / n / f"{n}.txt").write_bytes(f"{n}\n".encode())
        out.append(tmp_path / n)
    return out


def test_freed_workspace_tells_plugins_its_tabs_closed(u3k: Any, tmp_path: Path) -> None:
    # D-25: tabs dropped with a parked project never sent BufferClosed
    a, b, c = _projects(tmp_path, "pa", "pb", "pc")
    _settings(u3k, {"projects": {"keep_warm": 1}})
    closed: list[str] = []
    u3k.app.bus.on(BufferClosed, lambda e: closed.append(Path(e.path).name))
    u3k.workspace.load(a)
    wait_project(u3k)
    _open(u3k, a / "pa.txt")
    u3k.workspace.switch(b)
    wait_project(u3k)
    u3k.workspace.switch(c)  # pa falls out of the warm set
    wait_project(u3k)
    assert pump(lambda: "pa.txt" in closed)


def test_parked_workspace_catches_up_with_settings(u3k: Any, tmp_path: Path) -> None:
    # D-26: a project parked during a settings change came back with the old font / tabs
    a, b = _projects(tmp_path, "sa", "sb")
    u3k.workspace.load(a)
    wait_project(u3k)
    view = _open(u3k, a / "sa.txt")
    u3k.workspace.switch(b)
    wait_project(u3k)
    _settings(u3k, {"editor": {"tab_size": 7}})
    assert view.GetTabWidth() != 7  # parked: not configured yet
    u3k.workspace.switch(a)
    wait_project(u3k)
    assert u3k.views() == [view]
    assert view.GetTabWidth() == 7


def _no_disk_space(*_args: Any, **_kwargs: Any) -> None:
    raise OSError(28, "No space left on device")


def test_dont_save_without_hot_exit_discards_parked_tabs_too(
    u3k: Any, tmp_path: Path, answers: Any
) -> None:
    # D-20: "Don't Save" kept the changes in the session (back after a restart), and the
    # tabs of parked projects were not asked about at all
    a, b = _projects(tmp_path, "da", "db")
    _settings(u3k, {"session": {"hot_exit": False}})
    u3k.workspace.load(a)
    wait_project(u3k)
    _open(u3k, a / "da.txt").AddText("EDIT A ")
    u3k.workspace.switch(b)
    wait_project(u3k)
    _open(u3k, b / "db.txt").AddText("EDIT B ")
    sessions, local = u3k.app.sessions.sessions_dir, u3k.app.local_state
    answers.save = "discard"
    assert u3k.Close()
    pump(lambda: False, timeout=0.1)
    assert answers.calls == [("save", ["db.txt", "da.txt"])]
    assert (a / "da.txt").read_bytes() == b"da\n"
    for root in (a, b):
        session, buffers = SessionStore(sessions, local=local).load(root)
        assert buffers == {}
        assert not any(v.dirty for v in session.views())


def test_session_save_failure_asks_instead_of_refusing_to_close(
    u3k: Any, tmp_path: Path, answers: Any, monkeypatch: Any
) -> None:
    # D-21: a failing session write vetoed every close; the process had to be killed
    f = tmp_path / "f.txt"
    f.write_bytes(b"v1\n")
    _open(u3k, f).AddText("new ")
    monkeypatch.setattr(u3k.app.sessions, "save", _no_disk_space)
    answers.save = "cancel"
    u3k.Close()
    pump(lambda: False, timeout=0.05)
    assert u3k and answers.calls == [("save", ["f.txt"])]  # cancelled: still open
    answers.save = "save"
    u3k.Close()
    assert pump(lambda: not u3k)
    assert f.read_bytes() == b"new v1\n"


def test_failed_background_save_keeps_the_parked_project(
    u3k: Any, tmp_path: Path, answers: Any, monkeypatch: Any
) -> None:
    # D-21: the session of a project switched away from failed to save → only logged,
    # and its unsaved text was gone once the project was freed
    a, b = _projects(tmp_path, "fa", "fb")
    _settings(u3k, {"projects": {"keep_warm": 0}})
    u3k.workspace.load(a)
    wait_project(u3k)
    view = _open(u3k, a / "fa.txt")
    view.AddText("unsaved ")
    monkeypatch.setattr(u3k.app.sessions, "save", _no_disk_space)
    u3k.workspace.switch(b)
    wait_project(u3k)
    warm = u3k.workspace.warm
    assert pump(lambda: [ws.session_saved for ws in warm.values()] == [False])
    assert view and view.GetText() == "unsaved fa\n"  # kept, not freed
    answers.save = "discard"
    assert u3k.Close()
    assert answers.calls == [("save", ["fa.txt"])]


def test_autosave_skips_an_unchanged_session_and_reuses_texts(u3k: Any, tmp_path: Path) -> None:
    # W-6: the 15 s autosave copied every modified tab and rewrote session.json each time
    from untitled3000.ui.workspace import folded_lines

    (a,) = _projects(tmp_path, "pa")
    src = a / "code.py"
    src.write_bytes(b"def f():\n    x = 1\n    return x\n\n\ndef g():\n    pass\n")
    u3k.workspace.load(a)
    wait_project(u3k)
    view = _open(u3k, src)
    view.AppendText("# edited\n")
    ws = u3k.workspace
    done: list[object] = []
    assert ws.save_async(lambda e: done.append(e), only_if_changed=True)
    assert pump(lambda: done == [None])
    session_file = ws.store.session_file(a)  # .untitled/local/session.json
    stamp = session_file.stat().st_mtime_ns
    texts = dict(ws._texts)
    assert ws.save_async(lambda e: done.append(e), only_if_changed=True)
    assert done == [None, None]  # answered at once: nothing to write
    assert session_file.stat().st_mtime_ns == stamp
    assert all(ws._texts[k][1] is texts[k][1] for k in texts)  # not copied out again
    view.AppendText("# more\n")
    assert ws.save_async(lambda e: done.append(e), only_if_changed=True)
    assert pump(lambda: len(done) == 3)
    assert "# more" in next(ws.store.dir_for(a).glob("buffers/*.txt")).read_text("utf-8")
    view.FoldLine(0, 0)  # wx.stc.STC_FOLDACTION_CONTRACT
    assert folded_lines(view) == [0] or not view.GetFoldLevel(0) & 0x2000
    view.SetSavePoint()
