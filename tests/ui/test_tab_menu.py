"""Tab context menu commands (ui/tab_ops.py): clicked vs active tab, split groups, one
batched Save / Don't Save / Cancel question, deleted files re-checked on disk."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import wx

from tests.ui.conftest import pump
from untitled3000.core.paths import normalize_path
from untitled3000.ui import tab_ops


def _open(u3k: Any, path: Path) -> Any:
    u3k.open_file(path)
    assert pump(lambda: u3k.find_view(normalize_path(path)) is not None)
    return u3k.find_view(normalize_path(path))


def _untitled(u3k: Any, n: int) -> list[Any]:
    views = [u3k.new_file() for _ in range(n)]
    for i, v in enumerate(views):
        v.buffer.title = f"t{i}"
        u3k._update_tab(v)
    return views


def test_tab_select_model() -> None:
    group = ["a", "b", "c", "d"]

    def sel(kind: str, target: str) -> list[str]:
        return tab_ops.select(
            kind,  # type: ignore[arg-type]
            group,
            target,
            dirty={"b"}.__contains__,
            deleted={"c", "d"}.__contains__,
        )

    assert sel("close", "b") == ["b"]
    assert sel("others", "b") == ["a", "c", "d"]
    assert sel("right", "b") == ["c", "d"]
    assert sel("right", "d") == []
    assert sel("unmodified", "a") == ["a", "c", "d"]
    assert sel("deleted", "a") == ["c", "d"]


def test_close_right_acts_on_clicked_tab_and_close_others_on_active(u3k, answers) -> None:
    a, b, _c, _d = _untitled(u3k, 4)
    u3k.focus_view(a)
    assert u3k.run_command("tab.close_right", {"index": 1}, "context_menu")
    assert pump(lambda: u3k.views() == [a, b])
    assert answers.calls == []  # nothing modified, no question
    e = u3k.new_file()
    u3k.focus_view(b)
    assert u3k.run_command("tab.close_others")  # palette / keys: the active tab
    assert pump(lambda: u3k.views() == [b])
    assert e not in u3k.views()


def test_close_others_asks_once_for_all_modified(u3k, answers) -> None:
    a, b, c = _untitled(u3k, 3)
    b.AddText("x")
    c.AddText("y")
    u3k.focus_view(a)
    answers.save = "cancel"
    assert u3k.run_command("tab.close_others")
    assert u3k.views() == [a, b, c]
    assert answers.calls == [("save", ["t1", "t2"])]  # one batched question
    answers.save = "discard"
    assert u3k.run_command("tab.close_others")
    assert u3k.views() == [a]
    assert answers.kinds() == ["save", "save"]


def test_close_saves_untitled_through_save_as(u3k, answers, tmp_path: Path) -> None:
    (a,) = _untitled(u3k, 1)
    a.AddText("hello")
    answers.save = "save"
    answers.save_paths = [tmp_path / "saved.txt"]
    assert u3k.run_command("tab.close", {"index": 0}, "context_menu")
    assert u3k.views() == []
    assert (tmp_path / "saved.txt").read_text() == "hello"
    # Save As cancelled → the tab stays open
    (b,) = _untitled(u3k, 1)
    b.AddText("x")
    assert u3k.run_command("tab.close")
    assert u3k.views() == [b] and b.dirty


def test_close_unmodified_keeps_modified_without_asking(u3k, answers) -> None:
    _a, b, _c = _untitled(u3k, 3)
    b.AddText("x")
    assert u3k.run_command("tab.close_unmodified")
    assert u3k.views() == [b]
    assert answers.calls == []
    assert not u3k.run_command("tab.close_unmodified")  # disabled: nothing to close


def test_tab_commands_stay_inside_the_split_group(u3k, answers) -> None:
    a, b, c, d = _untitled(u3k, 4)
    nb = u3k.notebook
    nb.Split(u3k.page_index(d), wx.RIGHT)
    pump(lambda: False, timeout=0.05)
    assert tab_ops.group_of(nb, a.page) == [a.page, b.page, c.page]
    assert u3k.run_command("tab.close_others", {"index": u3k.page_index(a)}, "context_menu")
    assert u3k.views() == [a, d]  # d is in the other group


def test_close_closes_non_editor_tab(u3k, answers) -> None:
    _untitled(u3k, 1)
    panel = wx.Panel(u3k.notebook)  # stands in for the documentation tab
    u3k.notebook.AddPage(panel, "Documentation", select=True)
    assert u3k.run_command("tab.close")
    assert u3k.notebook.GetPageCount() == 1


def test_close_with_deleted_files_rechecks_the_disk(u3k, answers, tmp_path: Path) -> None:
    gone, back, kept = tmp_path / "gone.txt", tmp_path / "back.txt", tmp_path / "kept.txt"
    for p in (gone, back, kept):
        p.write_text("x\n")
    vg, vb, vk = _open(u3k, gone), _open(u3k, back), _open(u3k, kept)
    gone.unlink()
    assert pump(lambda: vg.buffer.deleted_on_disk, timeout=6)
    vb.buffer.deleted_on_disk = True  # stale flag: the file exists
    u3k._update_tab(vb)
    assert u3k.run_command("tab.close_with_deleted_files")
    assert pump(lambda: vg not in u3k.views())
    assert vb in u3k.views() and not vb.buffer.deleted_on_disk
    assert "(deleted)" not in u3k.notebook.GetPageText(u3k.page_index(vb))
    assert vk in u3k.views()


def test_close_with_deleted_files_asks_for_modified(u3k, answers, tmp_path: Path) -> None:
    p = tmp_path / "d.txt"
    p.write_text("x\n")
    v = _open(u3k, p)
    v.AddText("edit")
    p.unlink()
    assert pump(lambda: v.buffer.deleted_on_disk, timeout=6)
    answers.save = "cancel"
    assert u3k.run_command("tab.close_with_deleted_files")
    assert pump(lambda: answers.calls == [("save", ["d.txt"])])
    assert v in u3k.views()


def test_tab_menu_lists_the_tab_commands(u3k, monkeypatch) -> None:
    _untitled(u3k, 2)
    seen: list[tuple[str, bool]] = []

    def popup(self: Any, menu: wx.Menu, *args: Any) -> bool:
        for item in menu.GetMenuItems():
            if not item.IsSeparator():
                seen.append((item.GetItemLabelText(), item.IsEnabled()))
        return True

    monkeypatch.setattr(type(u3k), "PopupMenu", popup)
    tab_ops.show_tab_menu(u3k, u3k.notebook.GetPage(1))
    labels = dict(seen)
    assert labels["Close Tab"] and labels["Close Other Tabs"]
    assert not labels["Close Tabs to the Right"]  # clicked tab is the last one
    assert not labels["Close Tabs With Deleted Files"]
    assert not labels["Copy File Name"] and not labels["Copy Full Path"]  # untitled: no file


def test_copy_text_model() -> None:
    path = Path("folder") / "name.tar.gz"
    assert tab_ops.copy_text("name", path) == "name.tar.gz"
    assert tab_ops.copy_text("path", path) == str(path)


class _Clipboard:
    def __init__(self) -> None:
        self.text: str | None = None

    def Open(self) -> bool:
        return True

    def Close(self) -> None:
        pass

    def SetData(self, data: Any) -> bool:
        self.text = data.GetText()
        return True


def test_copy_file_name_and_path_of_clicked_tab(u3k, monkeypatch, tmp_path: Path) -> None:
    clip = _Clipboard()
    monkeypatch.setattr(wx, "TheClipboard", clip)
    first = tmp_path / "first.py"
    second = tmp_path / "second.txt"
    first.write_text("a\n", encoding="utf-8")
    second.write_text("b\n", encoding="utf-8")
    _open(u3k, first)
    view = _open(u3k, second)
    index = u3k.notebook.GetPageIndex(view.page or view.GetParent())
    u3k.focus_view(u3k.find_view(normalize_path(first)))  # the active tab is another one
    assert u3k.run_command("tab.copy_file_name", {"index": index}, "context_menu")
    assert pump(lambda: clip.text == "second.txt")
    assert u3k.run_command("tab.copy_path", {"index": index}, "context_menu")
    assert pump(lambda: clip.text == str(normalize_path(second)))
    assert u3k.run_command("tab.copy_file_name")  # palette: the active tab
    assert pump(lambda: clip.text == "first.py")
    seen: list[tuple[str, bool]] = []

    def popup(self: Any, menu: wx.Menu, *args: Any) -> bool:
        seen.extend((i.GetItemLabelText(), i.IsEnabled()) for i in menu.GetMenuItems())
        return True

    monkeypatch.setattr(type(u3k), "PopupMenu", popup)
    tab_ops.show_tab_menu(u3k, u3k.notebook.GetPage(index))
    labels = dict(seen)
    assert labels["Copy File Name"] and labels["Copy Full Path"]
