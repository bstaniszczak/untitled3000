"""What one plugin changed in the editors and puts back when it stops
(``PluginRuntime.decorations``): its highlight indicators (numbers from the shared pool of
``ui/plugins/decor.py``) and their looks, the views it decorated, the caret styles it
changed and the undo groups it left open."""

from __future__ import annotations

from typing import TYPE_CHECKING

from untitled3000.core.disposable import Disposable
from untitled3000.ui.plugins import decor, margins

if TYPE_CHECKING:
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.plugins.wx_runtime import PluginRuntime


DEFAULT_HIGHLIGHT = "#e5c07b"


class RuntimeDecorations:
    """The editor-side state of one activation of a plugin."""

    def __init__(self, rt: PluginRuntime) -> None:
        self._rt = rt
        self._indicators: dict[str, int] = {}  # key -> indicator number (from decor's pool)
        # indicator number -> (style, colour) as last defined (definitions are per view)
        self._looks: dict[int, tuple[str, str]] = {}
        self._decorated: list[EditorView] = []
        self._carets: list[tuple[EditorView, int, bool]] = []  # (view, style, overtype) before
        self._undo_groups: list[Disposable] = []  # View.begin_undo_group handles still open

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
        accent = self._rt.host.app.theme.color("plugin_highlight", DEFAULT_HIGHLIGHT)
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
        decor.clear_annotations(ed, self._rt.name, key)
        margins.clear(ed, self._rt.name, key)  # margin and region markers (API 1.3.0)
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

    def dispose(self, errors: list[BaseException]) -> None:
        """The plugin stops: end open undo groups, remove decorations, restore carets,
        give the indicator numbers back (failures are appended to ``errors``)."""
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
