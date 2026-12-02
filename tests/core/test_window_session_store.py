"""Floating windows in the session store (F5): their hot-exit buffers are loaded (not taken
for orphans), duplicates across windows are dropped, "Don't Save" reaches them too."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from untitled3000.core.session import GroupState, Session, SessionStore, ViewState, WindowGeometry
from untitled3000.core.textfile import TextFormat
from untitled3000.core.window_session import (
    FloatingWindowState,
    dedupe,
    floating_windows,
    parse_active_window,
    set_windows,
)

FMT = TextFormat()


def tab(name: str, **kw: Any) -> ViewState:
    return ViewState(path=Path("/p") / name, display_name=name, **kw)


def untitled(bid: str, **kw: Any) -> ViewState:
    return ViewState(
        untitled_id=bid, display_name=f"untitled-{bid}", buffer_id=bid, dirty=True, **kw
    )


def window(*tabs: ViewState, x: int = 0) -> FloatingWindowState:
    return FloatingWindowState(WindowGeometry(x, 0, 400, 300), [GroupState(list(tabs))], 0)


def test_load_reads_the_buffers_of_floating_tabs(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    s = Session(groups=[GroupState([untitled("m")])])
    set_windows(s, [window(untitled("f"), tab("a.py", buffer_id="g", dirty=True))])
    store.save(s, {"m": ("main", FMT), "f": ("float", FMT), "g": ("file edit", FMT)})

    loaded, buffers = SessionStore(tmp_path).load(None)
    assert sorted(buffers) == ["f", "g", "m"]
    # nothing recovered into the main window: those buffers belong to the floating window
    assert [v.buffer_id for v in loaded.views()] == ["m"]
    [w] = floating_windows(loaded)
    assert [v.buffer_id for v in w.views()] == ["f", "g"]
    assert buffers["f"][0] == "float"


def test_missing_buffer_of_a_floating_tab_makes_it_clean(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    s = Session(groups=[GroupState([tab("m.py")])])
    set_windows(s, [window(tab("a.py", buffer_id="gone", dirty=True))])
    store.save(s)  # no buffer written for "gone"
    loaded, buffers = SessionStore(tmp_path).load(None)
    assert buffers == {}
    [w] = floating_windows(loaded)
    [v] = w.views()
    assert v.buffer_id is None and not v.dirty and v.path == Path("/p/a.py")


def test_a_saved_buffer_of_a_floating_tab_is_kept_by_the_next_save(tmp_path: Path) -> None:
    """The store deletes buffer files it loaded and no longer saves: a floating tab's buffer
    stays while the tab is saved again."""
    store = SessionStore(tmp_path)
    s = Session()
    set_windows(s, [window(untitled("f"))])
    store.save(s, {"f": ("float", FMT)})
    again = SessionStore(tmp_path)
    loaded, buffers = again.load(None)
    again.save(loaded, buffers)
    assert (store.dir_for(None) / "buffers" / "f.txt").exists()


def test_sessions_without_floating_windows_are_unchanged(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    s = Session(groups=[GroupState([tab("m.py"), untitled("m")])], misc={"x": 1})
    store.save(s, {"m": ("main", FMT)})
    loaded, _ = store.load(None)
    assert loaded.misc == {"x": 1}
    assert [v.display_name for v in loaded.views()] == ["m.py", "untitled-m"]


def test_recovered_main_tab_and_floating_tab_keep_the_floating_one(tmp_path: Path) -> None:
    """Downgrade then upgrade: the older build recovered the floating window's buffer as a
    main tab; the file still lists it in the floating window."""
    store = SessionStore(tmp_path)
    recovered = ViewState(untitled_id="f", display_name="recovered-f", buffer_id="f", dirty=True)
    s = Session(groups=[GroupState([tab("m.py"), recovered])])
    set_windows(s, [window(untitled("f"))])
    store.save(s, {"f": ("float", FMT)})
    loaded, buffers = SessionStore(tmp_path).load(None)
    assert [v.display_name for v in loaded.views()] == ["m.py"]
    assert [v.buffer_id for v in floating_windows(loaded)[0].views()] == ["f"]
    assert list(buffers) == ["f"]


def test_dedupe_prefers_the_floating_window_and_unsaved_text() -> None:
    s = Session(groups=[GroupState([tab("a.py"), tab("b.py", buffer_id="b", dirty=True)], 1)])
    w1 = window(tab("a.py"), tab("b.py"))
    w2 = window(tab("a.py"), untitled("u"), untitled("u"))
    assert dedupe(s, [w1, w2]) == 4
    assert [v.display_name for v in s.views()] == ["b.py"]  # it has the unsaved text
    assert s.groups[0].active == 0
    assert [v.display_name for v in w1.views()] == ["a.py"]
    assert [v.display_name for v in w2.views()] == ["untitled-u"]


def test_dedupe_keeps_a_second_unsaved_text_of_a_file_as_recovered() -> None:
    main_tab = tab(
        "a.py",
        buffer_id="x",
        dirty=True,
        syntax="python",
        disk_mtime_ns=5,
        disk_size=7,
        preview={"provider": "markdown"},
        preview_only="images",
    )
    s = Session(groups=[GroupState([main_tab])])
    w = window(tab("a.py", buffer_id="y", dirty=True))
    assert dedupe(s, [w]) == 0
    [main] = s.views()
    assert main.path is None and main.display_name == "recovered-x" and main.buffer_id == "x"
    assert main.untitled_id == "x" and main.syntax == "plain"
    assert (main.disk_mtime_ns, main.disk_size, main.preview, main.preview_only) == (
        None,
        None,
        None,
        None,
    )
    assert w.views()[0].path == Path("/p/a.py")


def test_dedupe_without_windows_changes_nothing() -> None:
    s = Session(groups=[GroupState([tab("a.py"), tab("a.py")])])
    assert dedupe(s, []) == 0
    assert len(s.views()) == 2


def test_a_window_emptied_by_dedupe_is_not_saved_and_not_active(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    s = Session(groups=[GroupState([tab("a.py", buffer_id="a", dirty=True)])])
    set_windows(s, [window(tab("b.py")), window(tab("a.py"), x=50)], active=1)
    store.save(s, {"a": ("text", FMT)})
    loaded, _ = SessionStore(tmp_path).load(None)
    [w] = floating_windows(loaded)
    assert [v.display_name for v in w.views()] == ["b.py"]
    assert parse_active_window(loaded.misc) is None  # the active one is gone: the main one


def test_active_window_survives_load(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    s = Session()
    set_windows(s, [window(tab("a.py")), window(tab("b.py"), x=50)], active=1)
    store.save(s)
    loaded, _ = SessionStore(tmp_path).load(None)
    assert parse_active_window(loaded.misc) == 1


def test_forget_buffers_reaches_floating_tabs(tmp_path: Path) -> None:
    store = SessionStore(tmp_path)
    s = Session(groups=[GroupState([untitled("m")])])
    set_windows(
        s, [window(untitled("f"), tab("a.py", buffer_id="g", dirty=True)), window(untitled("h"))]
    )
    store.save(s, {"m": ("m", FMT), "f": ("f", FMT), "g": ("g", FMT), "h": ("h", FMT)})
    store.forget_buffers(None, ["f", "g", "h"])
    doc = json.loads((store.dir_for(None) / "session.json").read_text(encoding="utf-8"))
    [w] = doc["misc"]["windows"]  # the window of only "h" is gone
    [v] = [t for g in w["groups"] for t in g["tabs"]]
    assert v["path"] is not None and v.get("buffer_id") is None and not v.get("dirty")
    loaded, buffers = SessionStore(tmp_path).load(None)
    assert list(buffers) == ["m"]  # nothing recovered either
    assert [v.buffer_id for v in loaded.views()] == ["m"]
