"""The editor's implementation of ``untitled3000.api`` (one :class:`PluginRuntime` per
active plugin; views and windows are thin wrappers made on demand).

Every call *into* plugin code (commands, event handlers, quick panel / open_file callbacks,
``run_async`` results) goes through :meth:`PluginRuntime.guard`: an exception is written
to the Plugins log and reported once in the status bar — it never reaches the editor.

Positions: the API speaks *character* offsets, Scintilla UTF-8 *byte* offsets; the
conversion uses ``PositionRelative`` / ``CountCharacters`` (linear in the offset — fine
for v1, wxPython has no line character index).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import copy
import inspect
import re
import site
import sys
from collections.abc import Callable, Coroutine, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from untitled3000 import api
from untitled3000.core import view_state
from untitled3000.core.async_bridge import run_async
from untitled3000.core.commands import CommandContext as CoreContext
from untitled3000.core.disposable import Disposable
from untitled3000.core.document import live_view
from untitled3000.core.view_scroll import SCROLL_AT, clamp_line, first_row_for
from untitled3000.ui.plugins import decor, margins

if TYPE_CHECKING:
    from untitled3000.services.plugin_env import EnvInfo
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.main_frame import MainFrame
    from untitled3000.ui.plugins.host import PluginHost, PluginRecord

DEFAULT_HIGHLIGHT = "#e5c07b"
CARET_INS_MASK = 0xF  # Scintilla SC_CARETSTYLE_INS_MASK: the caret style of insert mode


# -- positions -------------------------------------------------------------------------------
def to_byte(ed: EditorView, pos: int) -> int:
    if pos <= 0:
        return 0
    b = ed.PositionRelative(0, pos)
    return ed.GetLength() if b < 0 or (b == 0 and pos > 0) else b


def to_char(ed: EditorView, byte: int) -> int:
    byte = max(0, min(byte, ed.GetLength()))
    return ed.CountCharacters(0, byte)


def to_bytes(ed: EditorView, positions: Sequence[int]) -> list[int]:
    """:func:`to_byte` of many positions, in one pass: sorted, each step starts at the
    previous position instead of the start of the document (N hits cost one scan of the
    text, not N; W-24)."""
    out = [0] * len(positions)
    char = byte = 0  # the anchor: char offset ``char`` is byte offset ``byte``
    length = -1
    for i in sorted(range(len(positions)), key=lambda i: positions[i]):
        pos = positions[i]
        if pos <= 0:
            continue
        if pos != char:
            b = ed.PositionRelative(byte, pos - char)
            if b < 0 or b <= byte:  # past the end
                if length < 0:
                    length = ed.GetLength()
                b = length
            char, byte = pos, b
        out[i] = byte
    return out


def to_chars(ed: EditorView, offsets: Sequence[int]) -> list[int]:
    """:func:`to_char` of many byte offsets, in one pass (see :func:`to_bytes`)."""
    size = ed.GetLength()
    out = [0] * len(offsets)
    char = byte = 0
    for i in sorted(range(len(offsets)), key=lambda i: offsets[i]):
        b = max(0, min(offsets[i], size))
        if b != byte:
            char += ed.CountCharacters(byte, b)
            byte = b
        out[i] = char
    return out


def _int(what: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{what} must be an int, not {type(value).__name__}")
    return value


def _region(r: api.Region | tuple[int, int]) -> tuple[int, int]:
    return (r.a, r.b) if isinstance(r, api.Region) else (int(r[0]), int(r[1]))


# -- view ------------------------------------------------------------------------------------
def _document(ed: EditorView) -> object:
    """What a plugin's View stands for: the editor's document (``core/document.py``), so a
    handle stays valid when its tab moves to another window as a new editor."""
    return getattr(ed, "owner", ed)


class WxView(api.View):
    __slots__ = ("_ed", "_rt")

    def __init__(self, ed: EditorView, rt: PluginRuntime) -> None:
        self._ed = ed
        self._rt = rt

    def __eq__(self, other: object) -> bool:
        return isinstance(other, WxView) and _document(other._ed) is _document(self._ed)

    def __hash__(self) -> int:
        return id(_document(self._ed))

    def __repr__(self) -> str:
        return f"<View {self.id} {self.path or 'untitled'}>"

    @property
    def editor(self) -> EditorView:
        """The underlying widget (editor-internal; plugins don't use it)."""
        ed = live_view(self._ed)  # a tab moved to another window: the view showing it now
        if ed is None:
            raise RuntimeError("the view was closed")
        return ed

    @property
    def id(self) -> int:
        return self.editor.buffer.id

    @property
    def path(self) -> Path | None:
        return self.editor.buffer.path

    @property
    def syntax(self) -> str:
        return self.editor.buffer.syntax

    @property
    def is_dirty(self) -> bool:
        return bool(self.editor.dirty)

    @property
    def is_alive(self) -> bool:
        return live_view(self._ed) is not None

    def text(self) -> str:
        return self.editor.GetText()

    def substr(self, region: api.Region) -> str:
        ed = self.editor
        a, b = to_bytes(ed, (region.begin, region.end))
        return ed.GetTextRange(a, b)

    def length(self) -> int:
        ed = self.editor
        return ed.CountCharacters(0, ed.GetLength())

    def line_count(self) -> int:
        return self.editor.GetLineCount()

    def line_of(self, pos: int) -> int:
        ed = self.editor
        return ed.LineFromPosition(to_byte(ed, pos))

    def line_region(self, line: int) -> api.Region:
        ed = self.editor
        line = max(0, min(line, ed.GetLineCount() - 1))
        a, b = to_chars(ed, (ed.PositionFromLine(line), ed.GetLineEndPosition(line)))
        return api.Region(a, b)

    def selections(self) -> list[api.Region]:
        ed = self.editor
        raw = ed.selections()
        flat = to_chars(ed, [p for pair in raw for p in pair])
        sels = [api.Region(flat[2 * i], flat[2 * i + 1]) for i in range(len(raw))]
        main = ed.GetMainSelection()
        if 0 < main < len(sels):
            sels.insert(0, sels.pop(main))
        return sels

    def set_selections(
        self, regions: Sequence[api.Region | tuple[int, int]], main: int = 0
    ) -> None:
        ed = self.editor
        pairs = [_region(r) for r in regions]
        if not pairs:
            raise ValueError("set_selections needs at least one region")
        flat = to_bytes(ed, [p for pair in pairs for p in pair])
        ed.set_selections([(flat[2 * i], flat[2 * i + 1]) for i in range(len(pairs))], main)

    def insert(self, pos: int, text: str) -> None:
        ed = self.editor
        ed.InsertText(to_byte(ed, pos), text)

    def replace(self, region: api.Region, text: str) -> None:
        ed = self.editor
        a, b = to_bytes(ed, (region.begin, region.end))
        ed.SetTargetRange(a, b)
        ed.ReplaceTarget(text)

    def edit(self) -> AbstractContextManager[None]:
        return self.editor.undo_group()

    def set_text(self, text: str, *, minimal: bool = True) -> bool:
        if not isinstance(text, str):
            raise TypeError(f"set_text needs a str, not {type(text).__name__}")
        return self.editor.replace_all_text(text, minimal=minimal)

    # -- scrolling (display rows ↔ document lines: Scintilla's contraction state) ----------
    def visible_lines(self) -> tuple[int, int]:
        ed = self.editor
        count = ed.GetLineCount()
        top = ed.GetFirstVisibleLine()
        first = clamp_line(ed.DocLineFromVisible(top), count)
        last = clamp_line(ed.DocLineFromVisible(top + self.page_lines() - 1), count)
        return first, max(first, last)

    def scroll_to_line(self, line: int, *, at: api.ScrollAt = "top") -> None:
        if at not in SCROLL_AT:
            raise ValueError(f'at must be "top", "center" or "bottom", not {at!r}')
        ed = self.editor
        line = clamp_line(_int("line", line), ed.GetLineCount())
        rows = ed.WrapCount(line) if ed.GetLineVisible(line) else 1
        row = ed.VisibleFromDocLine(line)
        ed.SetFirstVisibleLine(first_row_for(row, rows, self.page_lines(), at))

    def scroll_lines(self, n: int) -> None:
        ed = self.editor
        ed.SetFirstVisibleLine(max(ed.GetFirstVisibleLine() + _int("n", n), 0))

    def page_lines(self) -> int:
        return max(self.editor.LinesOnScreen(), 1)

    def shift_line(self, line: int, n: int) -> int:
        ed = self.editor
        count = ed.GetLineCount()
        row = ed.VisibleFromDocLine(clamp_line(_int("line", line), count)) + _int("n", n)
        return clamp_line(ed.DocLineFromVisible(max(row, 0)), count)

    def begin_undo_group(self) -> Disposable:
        ed = self.editor
        if self._rt.stopped:
            return Disposable()
        ed.BeginUndoAction()
        return self._rt.open_undo_group(ed)

    def set_caret(
        self, style: api.CaretStyle | None = None, *, overtype: bool | None = None
    ) -> None:
        import wx.stc as stc

        if style not in (None, "line", "block"):
            raise ValueError(f'caret style must be "line" or "block", not {style!r}')
        if overtype is not None and not isinstance(overtype, bool):
            raise TypeError(f"overtype must be a bool, not {type(overtype).__name__}")
        ed = self.editor
        if self._rt.stopped:
            return
        self._rt.remember_caret(ed)
        if style is not None:
            base = stc.STC_CARETSTYLE_BLOCK if style == "block" else stc.STC_CARETSTYLE_LINE
            # keep the flags above the insert-mode bits (overstrike / block-after styles)
            ed.SetCaretStyle((ed.GetCaretStyle() & ~CARET_INS_MASK) | base)
        if overtype is not None:
            ed.SetOvertype(overtype)

    # -- decorations ---------------------------------------------------------------------
    def highlight(
        self,
        key: str,
        regions: Iterable[api.Region],
        *,
        style: api.HighlightStyle = "box",
        color: str | None = None,
    ) -> None:
        ed = self.editor
        rs = list(regions)
        flat = to_bytes(ed, [p for r in rs for p in (r.begin, r.end)])
        ranges = [(flat[2 * i], flat[2 * i + 1]) for i in range(len(rs))]
        self._rt.paint_indicator(ed, key, style, color, ranges)

    def mark_lines(self, key: str, lines: Iterable[int], *, color: str | None = None) -> None:
        ed = self.editor
        last = ed.GetLineCount() - 1
        ranges = []
        for line in lines:
            if 0 <= line <= last:
                start, end = ed.PositionFromLine(line), ed.GetLineEndPosition(line)
                if end == start:  # empty line: cover the line break so it shows
                    end = ed.PositionFromLine(line + 1) if line < last else start
                ranges.append((start, end))
        self._rt.paint_indicator(ed, key, "line", color, ranges)

    def annotate(self, key: str, line: int, text: str | None) -> None:
        ed = self.editor
        self._rt.touch(ed)
        margins.track(ed, self._rt.host.app)  # notes follow edits (API 1.3.0)
        decor.set_annotation(ed, (self._rt.name, key), line, text)

    def clear_decorations(self, key: str | None = None) -> None:
        self._rt.clear_view(self.editor, key)

    # -- API 1.3: margin and region markers
    def set_margin_markers(self, key: str, markers: Mapping[int, api.MarginMarker]) -> None:
        from untitled3000.core import plugin_marks as pm

        key = pm.check_key(key)
        if not isinstance(markers, Mapping):
            raise TypeError("markers must be a dict: line -> api.MarginMarker")
        checked: dict[int, pm.MarginMark] = {}
        for line, m in markers.items():
            ln = pm.check_line(line)
            if not isinstance(m, api.MarginMarker):
                raise TypeError(f"a marker must be an api.MarginMarker, not {type(m).__name__}")
            checked[ln] = pm.check_margin_marker(
                m.text, m.icon, m.color, m.tooltip, m.command, m.args
            )
        ed = self.editor
        if self._rt.stopped:
            return
        self._rt.touch(ed)
        margins.set_marks(ed, self._rt.host.app, (self._rt.name, key), checked)

    def clear_margin_markers(self, key: str | None = None) -> None:
        if key is not None:
            from untitled3000.core.plugin_marks import check_key

            check_key(key)
        margins.clear(self.editor, self._rt.name, key, regions=False)

    def set_region_markers(self, key: str, regions: Sequence[api.RegionMarker]) -> None:
        from untitled3000.core import plugin_marks as pm

        key = pm.check_key(key)
        if isinstance(regions, str | bytes) or not isinstance(regions, Sequence):
            raise TypeError("regions must be a list of api.RegionMarker")
        checked: list[pm.RegionMark] = []
        for r in regions:
            if not isinstance(r, api.RegionMarker):
                raise TypeError(f"a region must be an api.RegionMarker, not {type(r).__name__}")
            checked.append(
                pm.check_region_marker(r.start_line, r.end_line, r.style, r.color, r.label)
            )
        ed = self.editor
        if self._rt.stopped:
            return
        self._rt.touch(ed)
        margins.set_regions(ed, self._rt.host.app, (self._rt.name, key), checked)

    def clear_region_markers(self, key: str | None = None) -> None:
        if key is not None:
            from untitled3000.core.plugin_marks import check_key

            check_key(key)
        margins.clear(self.editor, self._rt.name, key, marks=False)

    # -- API 1.2: view state
    def get_state(self) -> dict[str, Any]:
        return view_state.get_state(self.editor.buffer.plugin_state, self._rt.name)

    def set_state(self, state: dict[str, Any]) -> None:
        buffer = self.editor.buffer
        states = view_state.set_state(buffer.plugin_state, self._rt.name, state)  # checks it
        if not self._rt.stopped:
            buffer.plugin_state = states

    # -- API 1.3: the view's window and project
    @property
    def window(self) -> api.Window | None:
        found = _place_of(self._rt.host.app, self.editor)
        return WxWindow(found[0], self._rt) if found is not None else None

    @property
    def project_root(self) -> Path | None:
        found = _place_of(self._rt.host.app, self.editor)
        return found[1] if found is not None else None

    def activate(self, *, focus: bool = True) -> bool:
        if not isinstance(focus, bool):
            raise TypeError(f"focus must be a bool, not {type(focus).__name__}")
        ed = live_view(self._ed)
        if ed is None or self._rt.stopped:
            return False
        for frame in list(self._rt.host.app.windows):
            if not frame or not any(v is ed for v in frame.views()):
                continue  # elsewhere, or parked with a project the window does not show
            if focus:
                if frame.IsIconized():
                    frame.Iconize(False)
                frame.Raise()
            area = frame.area_of_view(ed)  # its own area: a floating window's too
            if area is None:
                return False
            if focus:
                if area.floating:
                    area.host.Raise()
                frame.focus_area(area)  # before the selection: commands then act there
            # one selection (select_page also moves the focus): not focus_view on top of it
            area.notebook.select_page(ed.page or ed.GetParent(), focus=focus)
            return True
        return False


def _place_of(app: Any, ed: EditorView) -> tuple[MainFrame, Path | None] | None:
    """The window ``ed`` is in and its project's folder — the shown project's, or that of
    the parked (warm) project the tab belongs to."""
    for frame in list(app.windows):
        if not frame:
            continue
        if any(v is ed for v in frame.views()):
            return frame, frame.project_root
        manager = getattr(frame, "workspace", None)
        for ws in list(manager.warm.values()) if manager is not None else ():
            nb = ws.notebook
            if nb and any(
                getattr(nb.GetPage(i), "view", None) is ed for i in range(nb.GetPageCount())
            ):
                return frame, ws.root
    return None


# -- window ----------------------------------------------------------------------------------
class WxWindow(api.Window):
    __slots__ = ("_frame", "_rt")

    def __init__(self, frame: MainFrame, rt: PluginRuntime) -> None:
        self._frame = frame
        self._rt = rt

    @property
    def frame(self) -> MainFrame:
        if not self._frame:
            raise RuntimeError("the window was closed")
        return self._frame

    @property
    def project_root(self) -> Path | None:
        return self.frame.project_root

    def active_view(self) -> api.View | None:
        ed = self.frame.active_view()
        return WxView(ed, self._rt) if ed is not None else None

    def views(self) -> list[api.View]:
        return [WxView(v, self._rt) for v in self.frame.views()]

    def open_file(
        self,
        path: str | Path,
        *,
        line: int | None = None,
        column: int = 0,
        then: Callable[[api.View], None] | None = None,
    ) -> None:
        rt = self._rt

        def arrived(ed: EditorView) -> None:
            if line is not None:
                ln = max(0, min(line, ed.GetLineCount() - 1))
                start, end = ed.PositionFromLine(ln), ed.GetLineEndPosition(ln)
                pos = ed.PositionRelative(start, column) if column > 0 else start
                pos = end if pos < 0 or pos > end or (pos == 0 and column > 0) else pos
                ed.set_selections([(pos, pos)])
                ed.EnsureCaretVisible()
            if then is not None:
                rt.guard("open_file callback", then, WxView(ed, rt))

        self.frame.open_file(Path(path), then=arrived)

    def new_file(
        self,
        text: str = "",
        *,
        title: str | None = None,
        syntax: str | None = None,
        state: dict[str, Any] | None = None,
    ) -> api.View:
        frame = self.frame
        states = view_state.set_state({}, self._rt.name, state) if state is not None else {}
        ed = frame.new_file(plugin_state=states)
        if text:
            ed.SetText(text)
            ed.EmptyUndoBuffer()
            ed.SetSavePoint()
            ed.GotoPos(0)
        if syntax and ed.buffer.syntax != syntax:
            ed.set_syntax(syntax)
        if title:
            ed.buffer.title = title
            frame._update_tab(ed)
        return WxView(ed, self._rt)

    def status_message(self, text: str, timeout: float = 4.0) -> None:
        self.frame.set_status_message(text, timeout=timeout)

    def show_error(self, text: str) -> None:
        self.frame.show_error(text)

    def quick_panel(
        self,
        items: Sequence[api.QuickItem],
        on_select: Callable[[api.QuickItem], None],
        *,
        placeholder: str = "",
        on_cancel: Callable[[], None] | None = None,
    ) -> None:
        from untitled3000.ui.palette import QuickItem

        rt = self._rt
        rows = [QuickItem(i.text, i.hint, i) for i in items]

        def chosen(row: QuickItem) -> None:
            rt.guard("quick panel callback", on_select, row.payload)

        def cancelled() -> None:
            if on_cancel is not None:
                rt.guard("quick panel callback", on_cancel)

        self.frame.quick_panel().show(rows, chosen, placeholder=placeholder, on_cancel=cancelled)

    # -- API 1.2: web
    def web_dialog(
        self,
        entry: str,
        *,
        title: str,
        size: tuple[int, int] = (640, 480),
        data: Any = None,
    ) -> api.WebDialog:
        from untitled3000.core.webview import MAX_POST_BYTES, encode_json
        from untitled3000.ui.plugins.web import DialogSurface, check_entry

        rt = self._rt
        if rt.stopped:
            raise RuntimeError("the plugin has stopped")
        rel = check_entry(rt.path, entry)
        if not isinstance(title, str):
            raise TypeError(f"title must be a str, not {type(title).__name__}")
        w, h = (_int("size", v) for v in size)
        if w <= 0 or h <= 0:
            raise ValueError("size must be positive (width, height)")
        encode_json(data, max_bytes=MAX_POST_BYTES, what="dialog data")
        return DialogSurface(rt, self.frame, entry=rel, title=title, size=(w, h), data=data)

    # -- API 1.2: groups
    def groups(self) -> list[api.TabGroup]:
        return [g for _area, _local, g in self._all_groups()]

    def _areas(self) -> list[Any]:
        """The areas in display order: the main one, then the floating ones by window id."""
        areas = self.frame.areas
        return [areas.main, *sorted(areas.floating(), key=lambda a: a.window_id)]

    def _all_groups(self) -> list[tuple[Any, int, api.TabGroup]]:
        """``(area, index in its area, TabGroup)`` for every group of every area."""
        from untitled3000.ui.editor.page import EditorPage

        out: list[tuple[Any, int, api.TabGroup]] = []
        for area in self._areas():
            nb = area.notebook
            for local, (gid, pages) in enumerate(zip(nb.group_ids(), nb.groups(), strict=True)):
                views: list[api.View] = [
                    WxView(p.view, self._rt) for p in pages if isinstance(p, EditorPage)
                ]
                shown = nb.group_selection(gid)
                active = WxView(shown.view, self._rt) if isinstance(shown, EditorPage) else None
                group = api.TabGroup(
                    len(out), views, active, nb.group_rect(gid), window=area.window_id
                )
                out.append((area, local, group))
        return out

    def active_group(self) -> int:
        area = self.frame.areas.active
        nb = area.notebook
        gids = nb.group_ids()
        active = nb.active_group()
        local = gids.index(active) if active in gids else 0
        for area_, i, group in self._all_groups():
            if area_ is area and i == local:
                return group.index
        return 0

    def focus_group(self, target: int | api.GroupDirection) -> bool:
        from untitled3000.core.group_nav import DIRECTIONS
        from untitled3000.ui.group_focus import focus_group

        if isinstance(target, bool) or not isinstance(target, int | str):
            raise TypeError(f"target must be a group index or a direction, not {target!r}")
        if isinstance(target, str) and target not in DIRECTIONS:
            raise ValueError(f"unknown direction {target!r} (one of {', '.join(DIRECTIONS)})")
        frame = self.frame
        if isinstance(target, int):
            groups = self._all_groups()
            if not 0 <= target < len(groups):
                return False
            area, local, _group = groups[target]
        else:
            area, local = frame.areas.active, target  # a direction: inside the active area
        if area.floating:
            area.host.Raise()
        frame.focus_area(area)  # before the selection: commands then act there
        return focus_group(frame, local, area.notebook)

    # -- API 1.3: file dialogs
    def save_file_dialog(
        self,
        *,
        title: str = "Save As",
        default_path: str | Path | None = None,
        filters: Sequence[api.FileFilter] | None = None,
    ) -> api.Pending[Path | None]:
        from untitled3000.ui.plugins.host_services import file_dialog

        return file_dialog(
            self._rt, self.frame, "save", title=title, default_path=default_path, filters=filters
        )

    def open_file_dialog(
        self,
        *,
        title: str = "Open",
        default_path: str | Path | None = None,
        filters: Sequence[api.FileFilter] | None = None,
        multiple: bool = False,
    ) -> api.Pending[Path | list[Path] | None]:
        from untitled3000.ui.plugins.host_services import file_dialog

        return file_dialog(
            self._rt,
            self.frame,
            "open",
            title=title,
            default_path=default_path,
            filters=filters,
            multiple=multiple,
        )


# -- the rest of the context -----------------------------------------------------------------
class _Commands(api.Commands):
    def __init__(self, rt: PluginRuntime) -> None:
        self._rt = rt

    def execute(self, command_id: str, args: dict[str, Any] | None = None) -> bool:
        app = self._rt.host.app
        frame = app.active_window()
        if frame is not None:
            return frame.run_command(command_id, args, "api")
        return app.registry.execute(command_id, args, CoreContext(app=app))

    def exists(self, command_id: str) -> bool:
        return command_id in self._rt.host.app.registry

    def register(
        self,
        command_id: str,
        fn: Callable[..., Any],
        *,
        title: str | None = None,
        kind: api.CommandKind = "window",
        when: str | None = None,
        description: str | None = None,
    ) -> Disposable:
        d = self._rt.host.register_command(
            self._rt.record,
            command_id,
            fn,
            title=title,
            kind=kind,
            when=when,
            description=description,
        )
        return self._rt.subscriptions.add(d)


class _Events(api.Events):
    def __init__(self, rt: PluginRuntime) -> None:
        self._rt = rt

    def on(self, name: str, handler: Callable[[api.Event], None]) -> Disposable:
        if name not in api.EVENTS:
            raise ValueError(f"unknown event {name!r} (one of {', '.join(api.EVENTS)})")
        d = self._rt.host.add_handler(self._rt, name, handler)
        return self._rt.subscriptions.add(d)


class _Settings(api.Settings):
    def __init__(self, rt: PluginRuntime) -> None:
        self._rt = rt

    def get(self, key: str, default: Any = None, *, syntax: str | None = None) -> Any:
        return self._rt.host.app.settings.get(key, default, syntax=syntax)

    def get_own(self, key: str, default: Any = None) -> Any:
        return self._rt.host.app.settings.get(f"{self._rt.name}.{key}", default)

    # -- API 1.3: writing
    def set(self, key: str, value: Any, *, scope: api.SettingScope = "user") -> api.Pending[None]:
        from untitled3000.ui.plugins.host_services import write_setting

        return write_setting(self._rt, key, value, scope=scope, remove=False)

    def unset(self, key: str, *, scope: api.SettingScope = "user") -> api.Pending[None]:
        from untitled3000.ui.plugins.host_services import write_setting

        return write_setting(self._rt, key, None, scope=scope, remove=True)

    def inspect(self, key: str) -> api.SettingLayers:
        from untitled3000.ui.plugins.host_services import setting_target

        full = setting_target(self._rt, key).key  # TypeError / ValueError
        settings = self._rt.host.app.settings
        layers = settings.layer_values(full)
        return api.SettingLayers(
            full,
            value=copy.deepcopy(settings.get(full)),
            default=layers.get("default"),
            user=layers.get("user"),
            project=layers.get("project"),
            has_default="default" in layers,
            has_user="user" in layers,
            has_project="project" in layers,
        )

    # -- API 1.6: the settings schema
    def schema(self) -> list[api.SettingInfo]:
        from untitled3000.ui.plugins.host_services import setting_infos

        return setting_infos(self._rt)


def _no_exit(e: BaseException) -> BaseException:
    """A plugin's ``SystemExit`` as an ordinary error (it must not end the editor)."""
    if isinstance(e, SystemExit):
        err = RuntimeError(f"the plugin called sys.exit({e.code!r}); ignored")
        err.__traceback__ = e.__traceback__
        return err
    return e


async def _contained[T](coro: Coroutine[Any, Any, T]) -> T:
    """``coro`` with a ``SystemExit`` turned into an error: it would stop the editor's
    async runtime (the loop thread)."""
    try:
        return await coro
    except SystemExit as e:
        raise _no_exit(e) from None


class _Logger(api.Logger):
    def __init__(self, rt: PluginRuntime) -> None:
        self._rt = rt

    def _w(self, level: str, message: str, exc: BaseException | None = None) -> None:
        self._rt.host.log.write(self._rt.name, level, str(message), exc)

    def debug(self, message: str) -> None:
        self._w("debug", message)

    def info(self, message: str) -> None:
        self._w("info", message)

    def warning(self, message: str) -> None:
        self._w("warning", message)

    def error(self, message: str) -> None:
        self._w("error", message)

    def exception(self, message: str) -> None:
        self._w("error", message, sys.exc_info()[1])


class _Task(api.Task):
    def __init__(self, fut: concurrent.futures.Future[Any]) -> None:
        self.fut = fut
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True
        self.fut.cancel()

    @property
    def done(self) -> bool:
        return self.fut.done()


_FIELD_NAME = re.compile(r"[A-Za-z0-9_]+")


class _StatusField(api.StatusField):
    """A plugin's status bar field: one ``ui/extensions.StatusField`` per window, named
    ``plugin:<plugin>.<name>`` (never clashes with the subsystems' fields)."""

    def __init__(
        self,
        rt: PluginRuntime,
        name: str,
        *,
        width: int,
        order: int,
        collapse_when_empty: bool,
        on_click: Callable[[], None] | None,
        menu: Callable[[], Sequence[tuple[str, str]]] | None,
    ) -> None:
        self._rt = rt
        self._name = name
        self.key = f"plugin:{rt.name}.{name}"
        self._width = width
        self._order = order
        self._collapse = collapse_when_empty
        self._on_click = on_click
        self._menu = menu
        self._text = ""
        self._frames: list[tuple[MainFrame, Disposable]] = []
        self.disposed = False

    @property
    def name(self) -> str:
        return self._name

    @property
    def text(self) -> str:
        return self._text

    def attach(self, frame: MainFrame) -> None:
        """Add the field to ``frame`` (every window at creation, later ones on install)."""
        from untitled3000.ui.extensions import StatusField

        if self.disposed or any(f is frame for f, _ in self._frames):
            return
        spec = StatusField(
            self.key,
            self._width,
            order=self._order,
            collapse_when_empty=self._collapse,
            on_click=(lambda _pos: self._clicked()) if self._on_click is not None else None,
            menu=self._entries if self._menu is not None else None,
        )
        d = frame.ext.add_status_field(spec)
        self._frames.append((frame, d))
        if self._text:
            frame.ext.status.set(self.key, self._text)

    def _clicked(self) -> None:
        if self._on_click is not None:
            self._rt.guard(f"status field {self._name} click", self._on_click)

    def _entries(self) -> list[tuple[str, str]]:
        if self._menu is None:
            return []
        got = self._rt.guard(f"status field {self._name} menu", self._menu) or []
        try:
            return [(str(label), str(cmd)) for label, cmd in got]
        except (TypeError, ValueError) as e:
            self._rt.host.report(self._rt.record, f"status field {self._name} menu", e)
            return []

    def set(self, text: str, *, window: api.Window | None = None) -> None:
        if not isinstance(text, str):
            raise TypeError(f"a status field's text is a str, not {type(text).__name__}")
        if self.disposed or self._rt.stopped:
            return
        target = None
        if window is not None:
            if not isinstance(window, WxWindow):
                raise TypeError("window must be an api.Window of this editor")
            target = window.frame
        self._text = text
        self._frames = [(f, d) for f, d in self._frames if f]  # closed windows
        for frame, _d in self._frames:
            if target is None or frame is target:
                with contextlib.suppress(KeyError, RuntimeError):  # the field / window is gone
                    frame.ext.status.set(self.key, text)

    def dispose(self) -> None:
        if self.disposed:
            return
        self.disposed = True
        self._rt.host.ui.remove_field(self)
        frames, self._frames = self._frames, []
        for frame, d in frames:
            if frame:
                d.dispose()


class _TextInputHook:
    """One ``ctx.on_text_input`` registration (kept in ``PluginUI.text_hooks``)."""

    __slots__ = ("fn", "rt", "when")

    def __init__(
        self,
        rt: PluginRuntime,
        fn: api.TextInputHandler,
        when: Callable[[Mapping[str, Any]], bool] | None,
    ) -> None:
        self.rt = rt
        self.fn = fn
        self.when = when

    def __call__(self, ed: EditorView, text: str) -> bool:
        """True: the plugin consumed ``text``."""
        if self.rt.stopped:
            return False
        result = self.rt.guard("text input handler", self.fn, api.TextInput(self.rt.view(ed), text))
        return result is True


class PluginRuntime(api.PluginContext):
    """The :class:`api.PluginContext` of one activation of a plugin."""

    def __init__(self, host: PluginHost, record: PluginRecord) -> None:
        self.host = host
        self.record = record
        self.subscriptions = api.Subscriptions()
        self.stopped = False
        self._commands = _Commands(self)
        self._events = _Events(self)
        self._settings = _Settings(self)
        self._log = _Logger(self)
        self._tasks: set[_Task] = set()
        self._indicators: dict[str, int] = {}  # key -> indicator number (from decor's pool)
        # indicator number -> (style, colour) as last defined (definitions are per view)
        self._looks: dict[int, tuple[str, str]] = {}
        self._decorated: list[EditorView] = []
        self._site_paths: list[str] = []  # sys.path entries of its environment
        self._carets: list[tuple[EditorView, int, bool]] = []  # (view, style, overtype) before
        self._undo_groups: list[Disposable] = []  # View.begin_undo_group handles still open
        self._secrets: api.Secrets | None = None  # ctx.secrets (API 1.2)
        self._debug: api.Debug | None = None  # ctx.debug (API 1.3)

    # -- PluginContext ---------------------------------------------------------------------
    @property
    def name(self) -> str:
        return self.record.name

    @property
    def version(self) -> str:
        return self.record.manifest.version if self.record.manifest else ""

    @property
    def path(self) -> Path:
        return self.record.path

    @property
    def commands(self) -> api.Commands:
        return self._commands

    @property
    def events(self) -> api.Events:
        return self._events

    @property
    def settings(self) -> api.Settings:
        return self._settings

    @property
    def log(self) -> api.Logger:
        return self._log

    @property
    def window(self) -> api.Window | None:
        frame = self.host.app.active_window()
        return WxWindow(frame, self) if frame is not None else None

    @property
    def environment(self) -> api.Environment:
        frame = self.host.app.active_window()
        info = self.host.envs.environment(self.record, frame.project_root if frame else None)
        return api.Environment(info.kind, info.ready, info.python, info.bin_dir, info.site_packages)

    def run_async[T](
        self,
        work: Callable[[], T] | Coroutine[Any, Any, T],
        *,
        on_done: Callable[[T], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
    ) -> api.Task:
        app = self.host.app
        if inspect.iscoroutine(work):
            coro: Coroutine[Any, Any, T] = work
        elif callable(work):
            fn = work

            async def in_thread() -> T:
                return await asyncio.get_running_loop().run_in_executor(
                    app.runtime.plugin_executor, fn
                )

            coro = in_thread()
        else:
            raise TypeError("run_async needs a function or a coroutine")
        coro = _contained(coro)
        holder: list[_Task] = []

        def live() -> bool:
            t = holder[0] if holder else None
            if t is not None:
                self._tasks.discard(t)
            return not self.stopped and (t is None or not t.cancelled)

        def done(result: T) -> None:
            if live() and on_done is not None:
                self.guard("run_async on_done", on_done, result)

        def failed(exc: BaseException) -> None:
            if not live():
                return
            if on_error is not None:
                self.guard("run_async on_error", on_error, exc)
            else:
                self.host.report(self.record, "a background task failed", exc)

        fut = run_async(app.runtime, app.dispatcher, coro, on_done=done, on_error=failed)
        task = _Task(fut)
        holder.append(task)
        if not fut.done():
            self._tasks.add(task)
        return task

    def on_will_save(
        self,
        participant: api.SaveParticipant,
        *,
        order: int = 100,
        languages: Sequence[str] | None = None,
        timeout: float | None = None,
    ) -> Disposable:
        d = self.host.add_will_save(
            self, participant, order=order, languages=languages, timeout=timeout
        )
        return self.subscriptions.add(d)

    def set_context(
        self, key: str, value: api.ContextValue | None, *, view: api.View | None = None
    ) -> None:
        if self.stopped:
            return
        if view is not None and not isinstance(view, WxView):
            raise TypeError("view must be an api.View of this editor")
        self.host.ui.context.set(self.name, key, value, view.id if view is not None else None)
        toolbars = getattr(self.host.app, "tab_toolbars", None)
        if toolbars is not None:
            toolbars.context_changed()  # their `when` clauses (API 1.2.0)

    def status_field(
        self,
        name: str,
        *,
        width: int = 150,
        order: int = 100,
        collapse_when_empty: bool = False,
        on_click: Callable[[], None] | None = None,
        menu: Callable[[], Sequence[tuple[str, str]]] | None = None,
    ) -> api.StatusField:
        if self.stopped:
            raise RuntimeError("the plugin has stopped")
        if not isinstance(name, str) or _FIELD_NAME.fullmatch(name) is None:
            raise ValueError(f"status field name {name!r}: use letters, digits and _")
        for what, value in (("width", width), ("order", order)):
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{what} must be an int, not {type(value).__name__}")
        if width <= 0:
            raise ValueError("width must be a positive number of pixels")
        if on_click is not None and menu is not None:
            raise ValueError("give on_click or menu, not both")
        for what, fn in (("on_click", on_click), ("menu", menu)):
            if fn is not None and not callable(fn):
                raise TypeError(f"{what} must be a function")
        field = _StatusField(
            self,
            name,
            width=width,
            order=order,
            collapse_when_empty=bool(collapse_when_empty),
            on_click=on_click,
            menu=menu,
        )
        self.host.ui.add_field(field)  # ValueError: the name is taken
        for frame in self.host.app.windows:
            if frame:
                field.attach(frame)
        self.subscriptions.add(field.dispose)
        return field

    def on_text_input(
        self, handler: api.TextInputHandler, *, when: str | None = None
    ) -> Disposable:
        from untitled3000.core.when import compile_when

        if self.stopped:
            raise RuntimeError("the plugin has stopped")
        if not callable(handler):
            raise TypeError("a text input handler must be a function")
        if when is not None and not isinstance(when, str):
            raise TypeError(f"when must be a str, not {type(when).__name__}")
        pred = compile_when(when) if when else None  # WhenError is a ValueError
        hook = _TextInputHook(self, handler, pred)
        return self.subscriptions.add(self.host.ui.add_text_hook(hook))

    # -- API 1.2: providers
    def hover_provider(
        self,
        fn: api.HoverProvider,
        *,
        syntaxes: Sequence[str] | None = None,
        globs: Sequence[str] | None = None,
        timeout: float = 1.0,
    ) -> Disposable:
        return self._add_provider("hover", fn, syntaxes, globs, timeout)

    def definition_provider(
        self,
        fn: api.DefinitionProvider,
        *,
        syntaxes: Sequence[str] | None = None,
        globs: Sequence[str] | None = None,
        timeout: float = 2.0,
    ) -> Disposable:
        return self._add_provider("definition", fn, syntaxes, globs, timeout)

    # -- API 1.3: completion
    def completion_provider(
        self,
        fn: api.CompletionProvider,
        *,
        syntaxes: Sequence[str] | None = None,
        globs: Sequence[str] | None = None,
        trigger_characters: Sequence[str] = (),
        timeout: float = 1.0,
    ) -> Disposable:
        return self._add_provider("completion", fn, syntaxes, globs, timeout, trigger_characters)

    def _add_provider(
        self,
        kind: Literal["hover", "definition", "completion"],
        fn: Any,
        syntaxes: Any,
        globs: Any,
        timeout: Any,
        trigger_characters: Any = (),
    ) -> Disposable:
        if self.stopped:
            raise RuntimeError("the plugin has stopped")
        d = self.host.add_provider(
            self,
            kind,
            fn,
            syntaxes=syntaxes,
            globs=globs,
            timeout=timeout,
            trigger_characters=trigger_characters,
        )
        return self.subscriptions.add(d)

    # -- API 1.2: web
    def web_pane(
        self,
        pane_id: str,
        *,
        title: str | None = None,
        entry: str | None = None,
        placement: api.PanePlacement | None = None,
    ) -> api.WebSurface:
        return self.host.ui.web.create(self, pane_id, title=title, entry=entry, placement=placement)

    # -- API 1.2: previews
    def preview_provider(
        self,
        provider_id: str,
        *,
        title: str,
        entry: str = "web/index.html",
        syntaxes: Sequence[str] | None = None,
        globs: Sequence[str] | None = None,
        placement: api.PreviewPlacement = "side",
        mode: api.PreviewMode = "toggle",
        factory: api.PreviewFactory,
        debounce_ms: int = 300,
        content: str | None = None,
        applies: api.PreviewCondition | None = None,
        preview_only: Sequence[str] | None = None,
    ) -> api.PreviewProvider:
        from untitled3000.ui.plugins.previews import ProviderHandle, make_provider

        if self.stopped:
            raise RuntimeError("the plugin has stopped")
        provider = make_provider(
            self,
            provider_id,
            title=title,
            entry=entry,
            syntaxes=syntaxes,
            globs=globs,
            placement=placement,
            mode=mode,
            factory=factory,
            debounce_ms=debounce_ms,
            content=content,
            applies=applies,
            preview_only=preview_only,
        )
        handle = ProviderHandle(provider, self.host.app.previews.add(provider))
        self.subscriptions.add(handle)
        return handle

    def tab_toolbar(
        self,
        toolbar_id: str,
        *,
        syntaxes: Sequence[str] | None = None,
        globs: Sequence[str] | None = None,
        items: Sequence[api.ToolbarItem],
    ) -> api.TabToolbar:
        from untitled3000.ui.plugins.toolbars import PluginTabToolbar

        if self.stopped:
            raise RuntimeError("the plugin has stopped")
        bar = PluginTabToolbar(self, toolbar_id, syntaxes=syntaxes, globs=globs, items=items)
        bar.registration = self.host.app.tab_toolbars.add(bar)
        self.subscriptions.add(Disposable(bar.dispose))
        return bar

    # -- API 1.3: diagnostics
    def diagnostics(self, name: str) -> api.DiagnosticCollection:
        if self.stopped:
            raise RuntimeError("the plugin has stopped")
        return self.host.diagnostics.collection(self, name)

    # -- API 1.3: debugging
    @property
    def debug(self) -> api.Debug:
        if self._debug is None:
            self._debug = self.host.debug.api_for(self)
        return self._debug

    # -- API 1.3: file watching
    def watch(
        self,
        paths_or_globs: str | Path | Sequence[str | Path],
        fn: Callable[[Sequence[api.FileEvent]], None],
        *,
        root: str | Path | None = None,
        debounce_ms: int = 200,
        recursive: bool = True,
    ) -> Disposable:
        if self.stopped:
            raise RuntimeError("the plugin has stopped")
        return self.host.watches.watch(
            self, paths_or_globs, fn, root=root, debounce_ms=debounce_ms, recursive=recursive
        )

    # -- API 1.3: tree views
    def tree_view(
        self,
        view_id: str,
        *,
        title: str | None = None,
        provider: api.TreeDataProvider,
        placement: api.PanePlacement | None = None,
        show_filter: bool = False,
    ) -> api.TreeView:
        return self.host.ui.trees.create(
            self,
            view_id,
            title=title,
            provider=provider,
            placement=placement,
            show_filter=show_filter,
        )

    # -- API 1.2: backends
    def backend(
        self,
        name: str = "main",
        *,
        module: str | None = None,
        env: api.BackendEnv = "plugin",
        args: Sequence[str] = (),
        restart: bool = True,
    ) -> api.Backend:
        if self.stopped:
            raise RuntimeError("the plugin has stopped")
        return self.host.backends.backend(
            self, name, module=module, env=env, args=args, restart=restart
        )

    # -- API 1.2: secrets
    @property
    def secrets(self) -> api.Secrets:
        if self._secrets is None:
            from untitled3000.ui.plugins.secrets import for_runtime

            self._secrets = for_runtime(self)  # made on first use
        return self._secrets

    # -- API 1.4: trusted folders
    def is_trusted(self, path: Path | str | None = None) -> bool:
        if path is None:
            frame = self.host.app.active_window()
            root = frame.project_root if frame is not None else None
            return self.host.app.trust.is_trusted(root)
        if not isinstance(path, str | Path):
            raise TypeError(f"path must be a Path or str, not {type(path).__name__}")
        return self.host.app.trust.is_trusted(path)

    # -- API 1.3: storage
    @property
    def storage(self) -> api.Storage:
        return self.host.storages.global_store(self.name)

    @property
    def project_storage(self) -> api.Storage | None:
        frame = self.host.app.active_window()
        root = frame.project_root if frame is not None else None
        return self.host.storages.project_store(self.name, root) if root is not None else None

    def project_storage_for(self, project_root: Path) -> api.Storage:
        if not isinstance(project_root, str | Path):
            raise TypeError(f"project_root must be a Path, not {type(project_root).__name__}")
        return self.host.storages.project_store(self.name, Path(project_root))

    # -- API 1.3: clipboard
    @property
    def clipboard(self) -> api.Clipboard:
        from untitled3000.ui.plugins.host_services import WxClipboard

        return WxClipboard()

    # -- editor side -------------------------------------------------------------------------
    def add_site_packages(self, info: EnvInfo) -> None:
        """A ready private environment's site-packages (and its ``.pth`` entries) on
        ``sys.path`` while the plugin is active — appended: the editor's own packages win."""
        sp = info.site_packages
        if info.kind != "plugin" or not info.ready or sp is None or not sp.is_dir():
            return
        before = set(sys.path)
        site.addsitedir(str(sp))
        self._site_paths = [p for p in sys.path if p not in before]

    def remove_site_packages(self) -> None:
        for p in self._site_paths:
            while p in sys.path:
                sys.path.remove(p)
        self._site_paths = []

    def guard(self, what: str, fn: Callable[..., Any], *args: Any) -> Any:
        """Call plugin code; an exception goes to the Plugins log (returns None then)."""
        if self.stopped:
            return None
        try:
            return fn(*args)
        except (Exception, SystemExit) as e:  # sys.exit() in a plugin never ends the editor
            self.host.report(self.record, f"{what} failed", _no_exit(e))
            return None

    def command_context(self, ctx: CoreContext) -> api.CommandContext:
        window = WxWindow(ctx.window, self) if ctx.window is not None else None
        view = WxView(ctx.view, self) if ctx.view is not None else None
        return api.CommandContext(window, view, ctx.source)

    def view(self, ed: EditorView) -> WxView:
        return WxView(ed, self)

    def touch(self, ed: EditorView) -> None:
        if not any(v is ed for v in self._decorated):
            self._decorated.append(ed)

    def open_undo_group(self, ed: EditorView) -> Disposable:
        """The handle of an undo group just begun on ``ed`` (ended once: by the plugin or
        when it stops)."""

        def end() -> None:
            if handle in self._undo_groups:
                self._undo_groups.remove(handle)
            if ed:
                ed.EndUndoAction()

        handle = Disposable(end)
        self._undo_groups.append(handle)
        return handle

    def remember_caret(self, ed: EditorView) -> None:
        """Keep ``ed``'s caret style and overtype before this plugin's first change."""
        if not any(v is ed for v, _s, _o in self._carets):
            self._carets.append((ed, ed.GetCaretStyle(), bool(ed.GetOvertype())))

    def paint_indicator(
        self,
        ed: EditorView,
        key: str,
        style: str,
        color: str | None,
        ranges: list[tuple[int, int]],
    ) -> None:
        number = self._indicators.get(key)
        if number is None:
            number = self._indicators[key] = decor.allocate()
        self.touch(ed)
        accent = self.host.app.theme.color("plugin_highlight", DEFAULT_HIGHLIGHT)
        self._looks[number] = (style, color or accent)
        decor.define_indicator(ed, number, style, color or accent)
        decor.fill(ed, number, ranges)

    def view_moved(self, old: EditorView, new: EditorView) -> None:
        """``old``'s tab moved to another window as ``new``, a view of the same document
        (``ui/editor/move.py``): the highlights (indicator ranges are document data) get
        their definitions in the new view, and what is undone when the plugin stops (its
        decorations, the caret style it set) applies to the new view."""
        self._decorated = [new if v is old else v for v in self._decorated]
        self._carets = [(new if v is old else v, s, o) for v, s, o in self._carets]
        if not any(v is new for v in self._decorated):
            return
        for number in self._indicators.values():
            look = self._looks.get(number)
            if look is not None and decor.has_ranges(new, number):
                decor.define_indicator(new, number, *look)

    def clear_view(self, ed: EditorView, key: str | None) -> None:
        if not ed:
            return
        cleared: list[str] = []
        for k, number in list(self._indicators.items()):
            if key is None or k == key:
                decor.clear_indicator(ed, number)
                cleared.append(k)
        decor.clear_annotations(ed, self.name, key)
        margins.clear(ed, self.name, key)  # margin and region markers (API 1.3.0)
        self._release_unused(cleared)

    def _release_unused(self, keys: list[str]) -> None:
        """A highlight key no tab shows any more gives its slot back to the shared pool
        (there are only :data:`decor.INDICATOR_POOL` for all plugins together)."""
        for k in keys:
            number = self._indicators.get(k)
            if number is None:
                continue
            try:
                shown = any(v and decor.has_ranges(v, number) for v in self._decorated)
            except RuntimeError:  # a half-destroyed widget
                shown = True
            if not shown:
                del self._indicators[k]
                decor.release(number)

    def dispose(self) -> list[BaseException]:
        """Stop: cancel tasks, undo subscriptions, end open undo groups, remove decorations,
        restore carets."""
        self.stopped = True
        for t in list(self._tasks):
            t.cancel()
        self._tasks.clear()
        errors = self.subscriptions.dispose_all()
        self.host.ui.plugin_stopped(self.name)
        for group in reversed(list(self._undo_groups)):  # left open by the plugin
            try:
                group.dispose()
            except Exception as e:
                errors.append(e)
        self._undo_groups.clear()
        for ed in self._decorated:
            if ed:
                try:
                    self.clear_view(ed, None)
                except Exception as e:  # a half-destroyed widget
                    errors.append(e)
        self._decorated.clear()
        for ed, style, overtype in reversed(self._carets):
            if ed:
                try:
                    ed.SetCaretStyle(style)
                    ed.SetOvertype(overtype)
                except Exception as e:
                    errors.append(e)
        self._carets.clear()
        for number in self._indicators.values():
            decor.release(number)
        self._indicators.clear()
        self.remove_site_packages()
        return errors
