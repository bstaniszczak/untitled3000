"""The Docker pane (dockable AUI pane ``docker``): the project's compose services and their
containers, actions, the output of operations and live logs.

Layout (built the first time the pane is shown — startup budget):

* a header — the project and the Docker versions, or what is being checked;
* a tool row — Refresh; for the selected service Start, Stop, Restart, Rebuild, Pull, Logs,
  Shell; **All ▾** (the same for every service); Cancel while an operation runs;
* the container's Python packages for the language server (``ui/docker_packages``): what is
  copied / the progress, with *Copy Python packages for code intelligence* / *Refresh* /
  *Cancel Copying*;
* an explanation instead of the list when Docker can't be used (no compose file, no CLI,
  engine down, no Compose v2) — with how to fix it;
* the services (Service, State, Health, Ports, Containers; double-click = logs, right-click
  = actions) above a notebook: **Output** (operations) and one closable tab per log.

The pane only renders :class:`~untitled3000.ui.docker.controller.ProjectDockerState`; the
controller does the work.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import wx
import wx.aui as aui
import wx.stc as stc

from untitled3000.core.theme import Theme
from untitled3000.ui.editor import styling
from untitled3000.ui.fonts import mono_face

if TYPE_CHECKING:
    from untitled3000.core.docker_pane import Action, Explanation, PaneState
    from untitled3000.ui.docker.controller import DockerController, LogStream, ProjectDockerState
    from untitled3000.ui.main_frame import MainFrame

#: = core.docker_pane.ACTIONS (not imported at startup: this module is)
ACTIONS: tuple[Action, ...] = ("start", "stop", "restart", "rebuild", "pull")


def action_title(action: Action) -> str:
    return action.capitalize()


def explain(state: PaneState, **kw: str | None) -> Explanation:
    from untitled3000.core.docker_pane import explain as _explain

    return _explain(state, **kw)  # pyright: ignore[reportArgumentType]


COLUMNS = (("Service", 130), ("State", 120), ("Health", 80), ("Ports", 170), ("Containers", 200))
OUTPUT_TAB = "Output"


class OutputView(stc.StyledTextCtrl):
    """Read-only, bounded text: operation output or a container's log. Follows the end
    while the caret is on the last line."""

    def __init__(self, parent: wx.Window) -> None:
        super().__init__(parent, style=wx.BORDER_NONE)
        for m in range(5):
            self.SetMarginWidth(m, 0)
        self.SetUndoCollection(False)
        self.SetReadOnly(True)
        self.SetWrapMode(stc.STC_WRAP_NONE)
        self.SetLexer(stc.STC_LEX_NULL)

    def apply_theme(self, theme: Theme, face: str, size: int) -> None:
        styling.apply_base_style(self, theme, face, size)
        self.SetCaretLineVisible(False)
        for m in range(5):
            self.SetMarginWidth(m, 0)

    def _following(self) -> bool:
        return self.LineFromPosition(self.GetCurrentPos()) >= self.GetLineCount() - 2

    max_lines = 10000  # the view's own bound (the controller's buffer has the same)

    def _to_end(self) -> None:
        self.SetEmptySelection(self.GetLength())
        self.ScrollToLine(self.GetLineCount())

    def set_text(self, text: str) -> None:
        self.SetReadOnly(False)
        self.SetText(text)
        self.SetReadOnly(True)
        self._to_end()

    def append(self, lines: list[str], dropped: int = 0) -> None:
        """Add lines at the end; lines beyond :attr:`max_lines` go from the start (one
        delete per call — the caller batches)."""
        follow = self._following()
        self.SetReadOnly(False)
        try:
            self.AppendText("".join(f"{line}\n" for line in lines))
            excess = self.GetLineCount() - 1 - self.max_lines
            if excess > 0:
                self.DeleteRange(0, self.PositionFromLine(excess))
        finally:
            self.SetReadOnly(True)
        if follow:
            self._to_end()

    def text(self) -> str:
        return self.GetText()


class DockerPane(wx.Panel):
    def __init__(self, parent: wx.Window, frame: MainFrame) -> None:
        super().__init__(parent)
        self.frame = frame
        self.built = False
        self.st: ProjectDockerState | None = None
        self._theme: Theme | None = None
        self.buttons: dict[str, wx.Button] = {}
        self.logs: dict[str, OutputView] = {}
        self._selected: str | None = None
        self._tones: dict[str, wx.Colour] = {}

    @property
    def controller(self) -> DockerController:
        return self.frame.ext.get("docker")

    # == building ==========================================================================
    def ensure_built(self) -> None:
        if self.built:
            return
        self.built = True
        self.Freeze()
        try:
            self._build()
            if self._theme is not None:
                self._apply_theme(self._theme)
        finally:
            self.Thaw()
        self.Layout()

    def _build(self) -> None:
        outer = wx.BoxSizer(wx.VERTICAL)
        self.header = wx.StaticText(self, label="")
        outer.Add(self.header, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 6)
        tools = wx.BoxSizer(wx.HORIZONTAL)
        self._button(
            tools,
            "refresh",
            "Refresh",
            "Check Docker again and reload the services",
            lambda: self.controller.redetect(),
        )
        tools.AddSpacer(8)
        for action in ACTIONS:
            self._button(
                tools,
                action,
                action_title(action),
                f"{action_title(action)} the selected service",
                lambda a=action: self._act(a),
            )
        self._button(
            tools,
            "logs",
            "Logs",
            "Live logs of the selected service",
            lambda: self._with_service(self.controller.show_logs),
        )
        self._button(
            tools,
            "shell",
            "Shell",
            "A shell in the selected service (terminal)",
            lambda: self._with_service(self._shell),
        )
        tools.AddSpacer(8)
        self._button(
            tools,
            "all",
            "All ▾",
            "Start / stop / restart / rebuild / pull every service",
            self._all_menu,
        )
        tools.AddSpacer(8)
        self._button(
            tools,
            "cancel",
            "Cancel",
            "Stop the running operation",
            lambda: self.controller.cancel_operation(),
        )
        outer.Add(tools, 0, wx.EXPAND | wx.ALL, 4)

        # the container's Python packages for the language server (ui/docker_packages)
        self.packages_row = wx.Panel(self)
        prow = wx.BoxSizer(wx.HORIZONTAL)
        self.packages_button = wx.Button(self.packages_row, label="", style=wx.BU_EXACTFIT)
        self.packages_button.SetToolTip(
            "Copy the service's Python packages (site-packages) into a local cache, so the "
            "language server resolves imports and go to definition opens library files"
        )
        self.packages_button.Bind(wx.EVT_BUTTON, lambda e: self.controller.packages_action())
        self.packages_text = wx.StaticText(self.packages_row, label="")
        prow.Add(self.packages_button, 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 6)
        prow.Add(self.packages_text, 1, wx.ALIGN_CENTER_VERTICAL)
        self.packages_row.SetSizer(prow)
        self.packages_row.Hide()
        outer.Add(self.packages_row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        self.message = wx.Panel(self)
        ms = wx.BoxSizer(wx.VERTICAL)
        self.headline = wx.StaticText(self.message, label="")
        font = self.headline.GetFont()
        font.MakeBold()
        self.headline.SetFont(font)
        self.details = wx.StaticText(self.message, label="")
        ms.Add(self.headline, 0, wx.ALL, 8)
        ms.Add(self.details, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 8)
        self.message.SetSizer(ms)
        self.message.Bind(wx.EVT_SIZE, self._wrap_details)
        outer.Add(self.message, 0, wx.EXPAND)

        self.split = wx.SplitterWindow(self, style=wx.SP_LIVE_UPDATE | wx.SP_3DSASH)
        self.split.SetMinimumPaneSize(60)
        self.list = wx.ListCtrl(self.split, style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.BORDER_NONE)
        for i, (title, width) in enumerate(COLUMNS):
            self.list.InsertColumn(i, title, width=width)
        self.list.Bind(wx.EVT_LIST_ITEM_SELECTED, self._on_select)
        self.list.Bind(wx.EVT_LIST_ITEM_DESELECTED, self._on_select)
        self.list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self._on_activate)
        self.list.Bind(wx.EVT_CONTEXT_MENU, self._on_menu)
        self.notebook = aui.AuiNotebook(
            self.split,
            style=aui.AUI_NB_TOP
            | aui.AUI_NB_TAB_MOVE
            | aui.AUI_NB_SCROLL_BUTTONS
            | aui.AUI_NB_CLOSE_ON_ALL_TABS,
        )
        self.output = OutputView(self.notebook)
        self.notebook.AddPage(self.output, OUTPUT_TAB)
        self.notebook.Bind(aui.EVT_AUINOTEBOOK_PAGE_CLOSE, self._on_tab_close)
        self.split.SplitHorizontally(self.list, self.notebook, 120)
        self.split.SetSashGravity(0.4)
        outer.Add(self.split, 1, wx.EXPAND)
        self.SetSizer(outer)
        self._enable()

    def _button(
        self, sizer: wx.Sizer, name: str, label: str, tip: str, fn: Callable[[], object]
    ) -> None:
        b = wx.Button(self, label=label, style=wx.BU_EXACTFIT)
        b.SetToolTip(tip)
        b.Bind(wx.EVT_BUTTON, lambda e: fn())
        sizer.Add(b, 0, wx.RIGHT, 2)
        self.buttons[name] = b

    def _wrap_details(self, evt: wx.SizeEvent) -> None:
        evt.Skip()
        width = evt.GetSize().width - 20
        text = self.details.GetLabel()
        if width > 100 and text:
            self.details.SetLabel(text)
            self.details.Wrap(width)

    # == theme =============================================================================
    def apply_theme(self, theme: Theme) -> None:
        self._theme = theme
        if self.built:
            self._apply_theme(theme)

    def _apply_theme(self, theme: Theme) -> None:
        bg = styling.colour(theme.color("chrome_background", theme.color("background")))
        fg = styling.colour(theme.color("chrome_foreground", theme.color("foreground")))
        content = styling.colour(theme.color("background"))
        for w in (self, self.message, self.split, self.packages_row):
            w.SetBackgroundColour(bg)
        for w in (self.header, self.headline, self.details, self.packages_text):
            w.SetBackgroundColour(bg)
            w.SetForegroundColour(fg)
        self.list.SetBackgroundColour(content)
        self.list.SetForegroundColour(fg)
        settings = self.frame.app.settings
        face = mono_face(str(settings.get("editor.font_face", "Consolas")))
        size = int(settings.get("editor.font_size", 11))
        for view in (self.output, *self.logs.values()):
            view.apply_theme(theme, face, size)
        self._tones = {
            "running": styling.colour(theme.color("git_added", "#2ea043")),
            "problem": styling.colour(theme.color("diagnostic_error", "#f14c4c")),
            "stopped": styling.colour(theme.color("palette_hint", theme.color("foreground"))),
            "none": styling.colour(theme.color("palette_hint", theme.color("foreground"))),
        }
        if self.st is not None:
            self.update_rows(self.st)
        self.Refresh()

    # == rendering =========================================================================
    def show_project(self, st: ProjectDockerState | None) -> None:
        """Show ``st`` (the current project's Docker); a different project rebuilds the
        output and the log tabs, the same one only updates the state."""
        if not self.built:
            return
        if st is not self.st:
            self.st = st
            self._selected = None
            if st is not None:
                self.output.max_lines = st.output.max_lines
            self.output.set_text(st.output.text() if st is not None else "")
            for service in list(self.logs):
                self._remove_log_tab(service)
            if st is not None:
                for stream in st.logs.values():
                    self.open_log(stream, select=False)
        self.update_state(st)

    def update_state(self, st: ProjectDockerState | None) -> None:
        if not self.built or st is not self.st:
            return
        from untitled3000.core.paths import display_name

        if st is None:
            self.header.SetLabel("Docker")
            e = explain("no_project")
        else:
            name = display_name(st.root)
            info = st.info
            versions = ""
            if info is not None and info.ok:
                versions = f" — Docker {info.server_version}, Compose {info.compose_version}"
            where = f" (WSL: {st.distro})" if st.distro else ""
            self.header.SetLabel(f"{name}{where}{versions}")
            e = explain(
                st.state,
                problem=st.problem,
                distro=st.distro,
                platform=self.controller.platform,
            )
        ready = st is not None and st.ready
        self.headline.SetLabel(e.headline)
        self.details.SetLabel(e.details)
        width = self.message.GetSize().width - 20
        if width > 100:
            self.details.Wrap(width)
        self.message.Show(not ready)
        self.split.Show(ready or (st is not None and (len(st.output) > 0 or bool(st.logs))))
        if st is not None:
            self.update_rows(st)
        self.update_packages(st, layout=False)
        self._enable()
        self.Layout()

    def update_packages(self, st: ProjectDockerState | None, *, layout: bool = True) -> None:
        """The container packages line: state / progress and the copy / cancel button."""
        if not self.built or st is not self.st:
            return
        line = self.controller.packages_line(st)
        shown = line is not None
        if line is not None:
            if self.packages_text.GetLabel() != line.text:
                self.packages_text.SetLabel(line.text)
            if self.packages_button.GetLabel() != line.button:
                self.packages_button.SetLabel(line.button)
        if self.packages_row.IsShown() != shown:
            self.packages_row.Show(shown)
            layout = True
        if layout:
            self.packages_row.Layout()
            self.Layout()

    def update_rows(self, st: ProjectDockerState) -> None:
        if not self.built or st is not self.st:
            return
        keep = self.selected_service()
        lst = self.list
        lst.Freeze()
        try:
            lst.DeleteAllItems()
            for i, row in enumerate(st.rows):
                name = row.name if row.in_config else f"{row.name} (not in the compose file)"
                lst.InsertItem(i, name)
                lst.SetItem(i, 1, row.state)
                lst.SetItem(i, 2, row.health)
                lst.SetItem(i, 3, row.ports)
                lst.SetItem(i, 4, ", ".join(row.containers))
                colour = self._tones.get(row.tone)
                if colour is not None:
                    lst.SetItemTextColour(i, colour)
                if row.name == keep:
                    lst.Select(i)
        finally:
            lst.Thaw()
        self._selected = keep if any(r.name == keep for r in st.rows) else None
        self._enable()

    def set_note(self, text: str) -> None:
        if self.built:
            self.frame.set_status_message(f"Docker: {text}")

    def set_busy(self, st: ProjectDockerState) -> None:
        self._enable()

    def _enable(self) -> None:
        st = self.st
        ready = st is not None and st.ready
        sel = self.selected_service() is not None
        row = next((r for r in st.rows if r.name == self._selected), None) if st else None
        busy = st is not None and st.op is not None and st.op.running
        for name, b in self.buttons.items():
            if name == "refresh":
                b.Enable(st is not None)
            elif name == "cancel":
                b.Enable(busy)
            elif name == "all":
                b.Enable(ready and not busy)
            elif name in ACTIONS:
                ok = ready and sel and not busy
                if name == "rebuild":
                    ok = ok and row is not None and row.buildable
                b.Enable(ok)
            else:
                b.Enable(ready and sel)

    # == output and logs ===================================================================
    def show_output(self) -> None:
        if self.built:
            self.split.Show(True)
            self.Layout()
            self.notebook.SetSelection(self.notebook.GetPageIndex(self.output))

    def append_output(self, lines: list[str], dropped: int) -> None:
        if self.built:
            self.output.append(lines, dropped)

    def _log_label(self, stream: LogStream) -> str:
        return stream.service if stream.status == "live" else f"{stream.service} ({stream.status})"

    def open_log(self, stream: LogStream, *, select: bool = True) -> None:
        if not self.built:
            return
        view = self.logs.get(stream.service)
        if view is None:
            view = OutputView(self.notebook)
            if self._theme is not None:
                settings = self.frame.app.settings
                face = mono_face(str(settings.get("editor.font_face", "Consolas")))
                view.apply_theme(self._theme, face, int(settings.get("editor.font_size", 11)))
            self.logs[stream.service] = view
            self.notebook.AddPage(view, self._log_label(stream))
        view.max_lines = stream.buffer.max_lines
        view.set_text(stream.buffer.text())
        self.log_status(stream)
        if select:
            self.split.Show(True)
            self.Layout()
            self.select_log(stream.service)

    def select_log(self, service: str) -> None:
        view = self.logs.get(service)
        if view is not None:
            self.notebook.SetSelection(self.notebook.GetPageIndex(view))

    def append_log(self, stream: LogStream, lines: list[str], dropped: int) -> None:
        view = self.logs.get(stream.service)
        if view is not None:
            view.append(lines, dropped)

    def log_status(self, stream: LogStream) -> None:
        view = self.logs.get(stream.service)
        if view is not None:
            idx = self.notebook.GetPageIndex(view)
            if idx != wx.NOT_FOUND:
                self.notebook.SetPageText(idx, self._log_label(stream))

    def _remove_log_tab(self, service: str) -> None:
        view = self.logs.pop(service, None)
        if view is not None:
            idx = self.notebook.GetPageIndex(view)
            if idx != wx.NOT_FOUND:
                self.notebook.DeletePage(idx)

    def _on_tab_close(self, evt: aui.AuiNotebookEvent) -> None:
        page = self.notebook.GetPage(evt.GetSelection())
        if page is self.output:
            evt.Veto()  # the Output tab stays
            return
        service = next((s for s, v in self.logs.items() if v is page), None)
        if service is not None:
            self.logs.pop(service, None)
            self.controller.close_log(service)

    # == selection and actions =============================================================
    def selected_service(self) -> str | None:
        if not self.built or self.st is None:
            return None
        i = self.list.GetFirstSelected()
        if i < 0 or i >= len(self.st.rows):
            return None
        return self.st.rows[i].name

    def select_service(self, name: str) -> bool:
        if self.st is None:
            return False
        for i, row in enumerate(self.st.rows):
            if row.name == name:
                self.list.Select(i)
                self.list.Focus(i)
                self._selected = name
                self._enable()
                return True
        return False

    def _on_select(self, evt: wx.ListEvent) -> None:
        self._selected = self.selected_service()
        self._enable()

    def _on_activate(self, evt: wx.ListEvent) -> None:
        self._with_service(self.controller.show_logs)

    def _with_service(self, fn: Callable[[str], object]) -> None:
        service = self.selected_service()
        if service is not None:
            fn(service)

    def _act(self, action: Action, service: str | None = None) -> None:
        service = service or self.selected_service()
        if service is not None:
            self.controller.run_action(action, service)

    def _shell(self, service: str) -> None:
        c = self.controller
        c.open_shell(service, folder=c.current_folder())

    def _popup(self, entries: list[tuple[str, Callable[[], object] | None, bool]]) -> None:
        menu = wx.Menu()
        for label, fn, enabled in entries:
            if fn is None:
                menu.AppendSeparator()
                continue
            item = menu.Append(wx.ID_ANY, label)
            item.Enable(enabled)
            menu.Bind(wx.EVT_MENU, lambda e, fn=fn: fn(), item)
        self.PopupMenu(menu)
        menu.Destroy()

    def _all_menu(self) -> None:
        c = self.controller
        entries: list[tuple[str, Callable[[], object] | None, bool]] = [
            (f"{action_title(a)} All Services", lambda a=a: c.run_action(a, None), True)
            for a in ACTIONS
        ]
        self._popup(entries)

    def _on_menu(self, evt: wx.ContextMenuEvent) -> None:
        service = self.selected_service()
        st = self.st
        if service is None or st is None or not st.ready:
            return
        row = next((r for r in st.rows if r.name == service), None)
        c = self.controller
        busy = st.op is not None and st.op.running
        entries: list[tuple[str, Callable[[], object] | None, bool]] = [
            (
                f"{action_title(a)} {service}",
                lambda a=a: c.run_action(a, service),
                not busy and (a != "rebuild" or (row is not None and row.buildable)),
            )
            for a in ACTIONS
        ]
        entries += [
            ("", None, True),
            (f"Logs of {service}", lambda: c.show_logs(service), True),
            (f"Open Shell in {service}", lambda: self._shell(service), True),
            (
                "Run Command…",
                lambda: self.frame.run_command("docker.run_in_service", {"service": service}),
                True,
            ),
            ("", None, True),
            (
                "Copy Container Name",
                lambda: _copy(", ".join(row.containers) if row else ""),
                bool(row and row.containers),
            ),
        ]
        self._popup(entries)

    def has_focus(self, focus: wx.Window | None) -> bool:
        w = focus
        while w is not None:
            if w is self:
                return True
            w = w.GetParent()
        return False


def _copy(text: str) -> None:
    if text and wx.TheClipboard.Open():
        try:
            wx.TheClipboard.SetData(wx.TextDataObject(text))
        finally:
            wx.TheClipboard.Close()
