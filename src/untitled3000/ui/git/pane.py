"""Changes pane (dockable AUI pane ``git``): status of the active tab's repository.

Header (branch, ahead / behind, Fetch / Pull / Push / Refresh, Cancel while a network
command runs), the tree **Merge Conflicts / Staged Changes / Changes / Untracked** → files →
hunks → diff lines (loaded when a file is expanded), and the commit box (message, Amend,
Commit / Ctrl+Enter). Stage / Unstage / Discard act on the selection: whole sections, files,
hunks or single diff lines (multi-selection; one patch per file). Errors (e.g. a rejected
pre-commit hook) appear in full in the output box under the commit button.

Controls are created on first show (startup budget), like the Problems pane.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

import wx

from untitled3000.core.keymap import key_label
from untitled3000.core.theme import Theme
from untitled3000.ui.editor.styling import colour
from untitled3000.ui.fonts import mono_face

if TYPE_CHECKING:
    from untitled3000.core.gitdiff import FileDiff
    from untitled3000.services.git import StatusEntry
    from untitled3000.ui.git.bridge import GitBridge
    from untitled3000.ui.git.hub import RepoState
    from untitled3000.ui.git.model import SectionId
    from untitled3000.ui.main_frame import MainFrame

type ItemKind = Literal["section", "file", "hunk", "line", "info"]
type Action = Literal["stage", "unstage", "discard"]
MAX_AUTO_EXPAND_LINES = 1500  # diff lines shown expanded right away; larger files collapsed
MAX_HUNK_LINES = 4000  # longer hunks show a note instead of their lines


@dataclass(eq=False)
class _Item:
    kind: ItemKind
    section: SectionId | None = None
    entry: StatusEntry | None = None
    fd: FileDiff | None = None
    hunk: int = -1
    line: int = -1
    loaded: bool = False

    @property
    def rel(self) -> str | None:
        return self.entry.path if self.entry is not None else None


class GitPane(wx.Panel):
    def __init__(self, parent: wx.Window, frame: MainFrame) -> None:
        super().__init__(parent)
        self.frame = frame
        self.state: RepoState | None = None
        self._built = False
        self._theme: Theme | None = None
        self._shown_version = -1
        self._amend_prefill: str | None = None
        self._output: tuple[str, bool] = ("", False)

    @property
    def bridge(self) -> GitBridge:
        return self.frame.git

    # -- building ---------------------------------------------------------------------------
    def ensure_built(self) -> None:
        if self._built:
            return
        self._built = True
        self.Freeze()
        self.branch = wx.StaticText(self, label="")
        self.branch.SetFont(self.branch.GetFont().Bold())
        self.branch.SetToolTip("Click to switch branch")
        self.branch.Bind(wx.EVT_LEFT_UP, lambda e: self.frame.run_command("git.checkout_branch"))
        self.buttons: dict[str, wx.Button] = {}
        top = wx.BoxSizer(wx.HORIZONTAL)
        top.Add(self.branch, 1, wx.ALIGN_CENTER_VERTICAL | wx.LEFT, 4)
        for name, label, tip in (
            ("fetch", "Fetch", "git fetch --all"),
            ("pull", "Pull", "git pull (the current branch's upstream)"),
            ("push", "Push", "git push (sets the upstream on the first push)"),
            ("refresh", "↻", "Refresh the status"),
            ("cancel", "Cancel", "Stop the running fetch / pull / push"),
        ):
            b = wx.Button(self, label=label, style=wx.BU_EXACTFIT)
            b.SetToolTip(tip)
            b.Bind(wx.EVT_BUTTON, lambda e, n=name: self._on_button(n))
            self.buttons[name] = b
            top.Add(b, 0, wx.LEFT, 2)
        self.buttons["cancel"].Hide()
        self.info = wx.StaticText(self, label="")
        acts = wx.BoxSizer(wx.HORIZONTAL)
        for name, label, tip in (
            ("stage", "Stage", "Stage the selected sections / files / hunks / lines"),
            ("unstage", "Unstage", "Unstage the selection"),
            ("discard", "Discard", "Throw away the selected worktree changes (asks first)"),
            ("open", "Open", "Open the selected file"),
            ("diff", "Diff", "Show the selected file's diff in a tab"),
        ):
            b = wx.Button(self, label=label, style=wx.BU_EXACTFIT)
            b.SetToolTip(tip)
            b.Bind(wx.EVT_BUTTON, lambda e, n=name: self._on_button(n))
            self.buttons[name] = b
            acts.Add(b, 0, wx.RIGHT, 2)
        self.tree = wx.TreeCtrl(
            self,
            style=wx.TR_HIDE_ROOT
            | wx.TR_HAS_BUTTONS
            | wx.TR_LINES_AT_ROOT
            | wx.TR_MULTIPLE
            | wx.TR_FULL_ROW_HIGHLIGHT
            | wx.TR_NO_LINES
            | wx.BORDER_NONE,
        )
        self.tree.Bind(wx.EVT_TREE_ITEM_EXPANDING, self._on_expanding)
        self.tree.Bind(wx.EVT_TREE_ITEM_ACTIVATED, lambda e: self.activate(e.GetItem(), diff=True))
        self.tree.Bind(wx.EVT_TREE_ITEM_MENU, self._on_menu)
        self.tree.Bind(wx.EVT_TREE_KEY_DOWN, self._on_tree_key)
        self.message = wx.TextCtrl(self, style=wx.TE_MULTILINE | wx.TE_PROCESS_ENTER, size=(-1, 64))
        self.message.SetHint(f"Commit message ({key_label('ctrl+enter')} to commit)")
        self.message.Bind(wx.EVT_KEY_DOWN, self._on_message_key)
        self.amend = wx.CheckBox(self, label="Amend")
        self.amend.SetToolTip("Replace the last commit (its message is filled in)")
        self.amend.Bind(wx.EVT_CHECKBOX, self._on_amend)
        self.commit_button = wx.Button(self, label="Commit")
        self.commit_button.Bind(wx.EVT_BUTTON, lambda e: self.commit())
        crow = wx.BoxSizer(wx.HORIZONTAL)
        crow.Add(self.amend, 0, wx.ALIGN_CENTER_VERTICAL)
        crow.AddStretchSpacer()
        crow.Add(self.commit_button, 0)
        self.output = wx.TextCtrl(self, style=wx.TE_MULTILINE | wx.TE_READONLY, size=(-1, 90))
        self.output.Hide()
        s = wx.BoxSizer(wx.VERTICAL)
        s.Add(top, 0, wx.EXPAND | wx.ALL, 3)
        s.Add(self.info, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 6)
        s.Add(acts, 0, wx.EXPAND | wx.ALL, 3)
        s.Add(self.tree, 1, wx.EXPAND)
        s.Add(self.message, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, 3)
        s.Add(crow, 0, wx.EXPAND | wx.ALL, 3)
        s.Add(self.output, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 3)
        self.SetSizer(s)
        if self._theme is not None:
            self.apply_theme(self._theme)
        self.Thaw()
        text, error = self._output
        self.show_output(text, error=error)
        self.sync(force=True)

    @property
    def built(self) -> bool:
        return self._built

    def apply_theme(self, theme: Theme) -> None:
        self._theme = theme
        if not self._built:
            return
        bg = colour(theme.color("chrome_background", theme.color("background")))
        fg = colour(theme.color("chrome_foreground", theme.color("foreground")))
        tree_bg = colour(
            theme.color("sidebar_background", theme.color("chrome_background", "#000000"))
        )
        self.SetBackgroundColour(bg)
        for w in (self.branch, self.info, self.amend):
            w.SetBackgroundColour(bg)
            w.SetForegroundColour(fg)
        self.tree.SetBackgroundColour(tree_bg)
        self.tree.SetForegroundColour(
            colour(theme.color("sidebar_foreground", theme.color("foreground")))
        )
        ebg = colour(theme.color("background"))
        for w in (self.message, self.output):
            w.SetBackgroundColour(ebg)
            w.SetForegroundColour(colour(theme.color("foreground")))
        self._mono = wx.Font(
            wx.FontInfo(9).FaceName(
                mono_face(str(self.frame.app.settings.get("editor.font_face", "Consolas")))
            )
        )
        self._added = colour(theme.color("git_added", "#2ea043"))
        self._removed = colour(theme.color("git_deleted", "#f85149"))
        self._dim = colour(theme.color("palette_hint", "#7f838c"))
        self._fg = colour(theme.color("sidebar_foreground", theme.color("foreground")))
        self._shown_version = -1
        self.refresh()

    # -- data -------------------------------------------------------------------------------
    def sync(self, *, force: bool = False) -> None:
        """Follow the active tab's repository (else the project's)."""
        if not self._built:
            return
        st = self.bridge.current_state() if self.bridge.started else None
        if st is not self.state or force:
            self.state = st
            self._shown_version = -1
            self.refresh()
        elif (st.version if st is not None else -2) != self._shown_version:
            self.refresh()  # changed while the pane was hidden

    def repo_changed(self, st: RepoState) -> None:
        if not self._built:
            return
        if self.state is None or st is self.state:
            if self.state is None:
                self.sync()
            else:
                self.refresh()

    def refresh(self) -> None:
        if not self._built or not self:
            return
        st = self.state
        from untitled3000.ui.git.model import branch_text

        if st is None:
            self.branch.SetLabel("No git repository")
            self.info.SetLabel("Open a file or folder inside a git repository.")
        else:
            self.branch.SetLabel(f"{st.name}  ·  {branch_text(st.status, st.merge)}")
            busy = f"{st.busy} {st.progress}".rstrip() if st.busy else ""
            self.info.SetLabel(busy)
        self.info.Show(bool(self.info.GetLabel()))
        running = st is not None and st.op_future is not None and not st.op_future.done()
        if self.buttons["cancel"].IsShown() != running:
            self.buttons["cancel"].Show(running)
        for name in ("fetch", "pull", "push"):
            self.buttons[name].Enable(st is not None and not running)
        self.Layout()
        version = st.version if st is not None else -2
        # a hidden pane's tree is rebuilt when it is shown again (``sync`` from
        # ``MainFrame.after_layout_change``), not on every status change (W-16)
        if version != self._shown_version and self.frame.panes.is_shown("git"):
            self._shown_version = version
            self._rebuild()

    # -- tree -------------------------------------------------------------------------------
    def _data(self, item: wx.TreeItemId) -> _Item | None:
        if not item.IsOk():
            return None
        d = self.tree.GetItemData(item)
        return d if isinstance(d, _Item) else None

    def _key(self, d: _Item) -> tuple[Any, ...]:
        return (d.kind, d.section, d.rel, d.hunk, d.line)

    def _rebuild(self) -> None:
        from untitled3000.ui.git.model import entry_kind, sections, status_letter

        tree = self.tree
        expanded: set[tuple[Any, ...]] = set()
        selected: set[tuple[Any, ...]] = set()
        collapsed_sections: set[str] = set()
        root = tree.GetRootItem()
        if root.IsOk():
            for item in self._walk(root):
                d = self._data(item)
                if d is None:
                    continue
                if d.kind == "file" and tree.IsExpanded(item):
                    expanded.add(self._key(d))
                if d.kind == "section" and not tree.IsExpanded(item) and d.section:
                    collapsed_sections.add(d.section)
            for item in tree.GetSelections():
                d = self._data(item)
                if d is not None and d.kind in ("section", "file"):
                    selected.add(self._key(d))
        tree.Freeze()
        try:
            tree.DeleteAllItems()
            root = tree.AddRoot("")
            st = self.state
            status = st.status if st is not None else None
            if status is None:
                self._info(root, "…" if st is not None else "")
                return
            shown = 0
            to_expand: list[wx.TreeItemId] = []
            for sec in sections(status):
                if not sec.entries:
                    continue
                shown += 1
                si = tree.AppendItem(root, f"{sec.title}  ({len(sec.entries)})")
                tree.SetItemData(si, _Item("section", sec.id))
                tree.SetItemBold(si, True)
                for e in sec.entries:
                    label = f"{status_letter(e, sec.id)}  {e.path}"
                    if e.orig_path:
                        label += f"  ← {e.orig_path}"
                    fi = tree.AppendItem(si, label)
                    d = _Item("file", sec.id, e)
                    tree.SetItemData(fi, d)
                    c = self.bridge.tree_colour(entry_kind(e))
                    if c is not None:
                        tree.SetItemTextColour(fi, c)
                    if sec.id in ("staged", "changes"):
                        tree.SetItemHasChildren(fi, True)
                    if self._key(d) in expanded:
                        to_expand.append(fi)
                    if self._key(d) in selected:
                        tree.SelectItem(fi, True)
                if sec.id not in collapsed_sections:
                    tree.Expand(si)
            if not shown:
                self._info(root, "No changes" if status.clean else "No changes to show")
        finally:
            tree.Thaw()
        for fi in to_expand:
            tree.Expand(fi)

    def _info(self, parent: wx.TreeItemId, text: str) -> wx.TreeItemId:
        item = self.tree.AppendItem(parent, text)
        self.tree.SetItemData(item, _Item("info"))
        if hasattr(self, "_dim"):
            self.tree.SetItemTextColour(item, self._dim)
        return item

    def _walk(self, item: wx.TreeItemId) -> list[wx.TreeItemId]:
        out: list[wx.TreeItemId] = []
        child, cookie = self.tree.GetFirstChild(item)
        while child.IsOk():
            out.append(child)
            out.extend(self._walk(child))
            child, cookie = self.tree.GetNextChild(item, cookie)
        return out

    def _on_expanding(self, evt: wx.TreeEvent) -> None:
        item = evt.GetItem()
        d = self._data(item)
        if d is not None and d.kind == "file" and not d.loaded:
            self.load_hunks(item)
        evt.Skip()

    def load_hunks(self, item: wx.TreeItemId) -> None:
        """Fill a file item with its hunks and diff lines (background ``git diff``)."""
        d = self._data(item)
        st = self.state
        if d is None or d.rel is None or st is None or d.loaded:
            return
        d.loaded = True
        tree = self.tree
        if tree.GetChildrenCount(item, False) == 0:
            self._info(item, "…")
        staged = d.section == "staged"
        rel = d.rel
        version = st.version

        def done(fds: list[FileDiff]) -> None:
            if not self or st is not self.state or st.version != version:
                return
            target = self._find(
                lambda x: x.kind == "file" and x.section == d.section and x.rel == rel
            )
            if target is None:
                return
            self._fill(target, fds[0] if fds else None)

        self.bridge.hub.run(st, st.repo.diff(rel, staged=staged), on_done=done, refresh=False)

    def _fill(self, item: wx.TreeItemId, fd: FileDiff | None) -> None:
        tree = self.tree
        d = self._data(item)
        if d is None:
            return
        d.fd = fd
        tree.Freeze()
        try:
            tree.DeleteChildren(item)
            if fd is None:
                self._info(item, "No text changes")
                return
            if fd.binary:
                self._info(item, "Binary file")
                return
            if not fd.hunks:
                self._info(item, "No text changes (mode / rename only)")
                return
            total = sum(len(h.lines) for h in fd.hunks)
            hunk_items = []
            for i, h in enumerate(fd.hunks):
                hi = tree.AppendItem(item, h.header)
                tree.SetItemData(hi, _Item("hunk", d.section, d.entry, fd, i))
                if hasattr(self, "_dim"):
                    tree.SetItemTextColour(hi, self._dim)
                hunk_items.append(hi)
                if len(h.lines) > MAX_HUNK_LINES:
                    self._info(hi, f"{len(h.lines)} lines (too long to list; stage the hunk)")
                    continue
                for j, ln in enumerate(h.lines):
                    li = tree.AppendItem(hi, f"{ln.kind} {ln.text}")
                    tree.SetItemData(li, _Item("line", d.section, d.entry, fd, i, j))
                    if hasattr(self, "_mono"):
                        tree.SetItemFont(li, self._mono)
                        if ln.kind == "+":
                            tree.SetItemTextColour(li, self._added)
                        elif ln.kind == "-":
                            tree.SetItemTextColour(li, self._removed)
                        else:
                            tree.SetItemTextColour(li, self._dim)
            if total <= MAX_AUTO_EXPAND_LINES:
                for hi in hunk_items:
                    tree.Expand(hi)
        finally:
            tree.Thaw()

    def _find(self, pred: Any) -> wx.TreeItemId | None:
        root = self.tree.GetRootItem()
        if not root.IsOk():
            return None
        for item in self._walk(root):
            d = self._data(item)
            if d is not None and pred(d):
                return item
        return None

    def reload_file(self, rel: str) -> None:
        """Load the diffs of ``rel``'s file items again (expanded ones now, the others
        when expanded): they were older than the file."""
        root = self.tree.GetRootItem()
        if not root.IsOk():
            return
        for item in list(self._walk(root)):
            d = self._data(item)
            if d is None or d.kind != "file" or d.rel != rel:
                continue
            d.loaded = False
            if self.tree.IsExpanded(item):
                self.load_hunks(item)

    # -- public helpers (commands, tests) ---------------------------------------------------
    def file_item(self, section: SectionId, rel: str) -> wx.TreeItemId | None:
        return self._find(lambda d: d.kind == "file" and d.section == section and d.rel == rel)

    def section_item(self, section: SectionId) -> wx.TreeItemId | None:
        return self._find(lambda d: d.kind == "section" and d.section == section)

    def files(self, section: SectionId) -> list[str]:
        root = self.tree.GetRootItem() if self._built else None
        if root is None or not root.IsOk():
            return []
        out = []
        for item in self._walk(root):
            d = self._data(item)
            if d is not None and d.kind == "file" and d.section == section and d.rel:
                out.append(d.rel)
        return out

    def children(self, item: wx.TreeItemId) -> list[wx.TreeItemId]:
        out = []
        child, cookie = self.tree.GetFirstChild(item)
        while child.IsOk():
            out.append(child)
            child, cookie = self.tree.GetNextChild(item, cookie)
        return out

    def select(self, items: list[wx.TreeItemId]) -> None:
        self.tree.UnselectAll()
        for it in items:
            self.tree.SelectItem(it, True)

    # -- actions ----------------------------------------------------------------------------
    def _selection(self) -> list[_Item]:
        out = []
        for item in self.tree.GetSelections():
            d = self._data(item)
            if d is not None and d.kind != "info":
                out.append(d)
        return out

    def act(
        self, action: Action, items: list[_Item] | None = None, *, confirm: bool = True
    ) -> None:
        """Stage / unstage / discard the selection (or ``items``)."""
        st = self.state
        if st is None or st.status is None:
            return
        from untitled3000.ui.git.model import sections

        chosen = items if items is not None else self._selection()
        if not chosen:
            self.frame.set_status_message("Select files, hunks or lines in the Changes pane first")
            return
        allowed: set[str] = {
            "stage": {"conflicts", "changes", "untracked"},
            "unstage": {"staged"},
            "discard": {"changes", "untracked"},
        }[action]
        by_section = {s.id: s.entries for s in sections(st.status)}
        rels: list[str] = []
        patches: dict[int, tuple[FileDiff, dict[int, set[int] | None]]] = {}
        whole_hunks: set[tuple[int, int]] = set()
        for d in chosen:
            if d.section not in allowed:
                continue
            if d.kind == "section":
                rels += [e.path for e in by_section.get(d.section, ())]
            elif d.kind == "file" and d.rel:
                rels.append(d.rel)
            elif d.kind == "hunk" and d.fd is not None:
                patches.setdefault(id(d.fd), (d.fd, {}))[1][d.hunk] = None
                whole_hunks.add((id(d.fd), d.hunk))
        for d in chosen:
            if d.kind == "line" and d.fd is not None and d.section in allowed:
                if (id(d.fd), d.hunk) in whole_hunks or d.rel in rels:
                    continue
                if d.fd.hunks[d.hunk].lines[d.line].kind == " ":
                    continue
                sel = patches.setdefault(id(d.fd), (d.fd, {}))[1]
                lines = sel.setdefault(d.hunk, set())
                if lines is not None:
                    lines.add(d.line)
        rels = list(dict.fromkeys(rels))
        if not rels and not patches:
            self.frame.set_status_message(f"Nothing to {action} in the selection")
            return
        bridge = self.bridge
        if rels:
            if action == "stage":
                if not self._confirm_resolved(st, rels):
                    return
                bridge.stage(st, rels)
            elif action == "unstage":
                bridge.unstage(st, rels)
            else:
                bridge.discard(st, rels, confirm=confirm)
        for fd, sel in patches.values():
            if fd.path in rels:
                continue
            selection: dict[int, Collection[int] | None] = dict(sel)
            bridge.apply_selection(st, fd, selection, action, confirm=confirm)

    def _confirm_resolved(self, st: RepoState, rels: list[str]) -> bool:
        """Staging a conflicted file whose open tab still has conflict markers: ask."""
        from untitled3000.ui.git import dialogs

        bridge = self.bridge
        left = []
        for rel in rels:
            e = bridge.entry(st, rel)
            if e is None or not e.conflicted:
                continue
            view = self.frame.find_view(st.repo.abspath(rel))
            if view is not None and "<<<<<<<" in view.GetText():
                left.append(rel)
        if not left:
            return True
        names = ", ".join(r.rsplit("/", 1)[-1] for r in left)
        return dialogs.confirm(
            self.frame,
            f"{names} still contains conflict markers. Mark it as resolved anyway?",
            action="Stage",
        )

    def activate(self, item: wx.TreeItemId, *, diff: bool = False) -> None:
        """Open the file (at the hunk / line). Enter / double-click (``diff``) on a file:
        its diff in the diff view (``ui/diffview``) when that is on."""
        d = self._data(item)
        st = self.state
        if d is None or d.rel is None or st is None:
            if d is not None and d.kind == "section":
                self.tree.Toggle(item)
            return
        if diff and d.kind == "file" and d.section != "conflicts":
            from untitled3000.ui import diffview

            if diffview.enabled(self.frame.app):
                self.open_diff(d)
                return
        path = st.repo.abspath(d.rel)
        line = None
        if d.fd is not None and d.hunk >= 0:
            h = d.fd.hunks[d.hunk]
            line = h.new_start
            if d.kind == "line":
                ln = h.lines[d.line]
                line = ln.new_lineno or ln.old_lineno or line
        if d.entry is not None and "D" in (d.entry.worktree, d.entry.index) and not path.exists():
            self.open_diff(d)
            return
        if line is None:
            self.frame.open_file(path)
        else:
            from untitled3000.core.textpos import Pos

            self.frame.open_at(path, Pos(max(0, line - 1), 0))

    def open_diff(self, d: _Item) -> None:
        st = self.state
        if st is None or d.rel is None:
            return
        self.bridge.open_diff(
            st, d.rel, staged=d.section == "staged", untracked=d.section == "untracked"
        )

    def _on_button(self, name: str) -> None:
        st = self.state
        bridge = self.bridge
        if name in ("stage", "unstage", "discard"):
            self.act(name)  # type: ignore[arg-type]
            return
        if name in ("open", "diff"):
            sel = [d for d in self._selection() if d.rel is not None]
            if not sel:
                self.frame.set_status_message("Select a file first")
                return
            if name == "open":
                item = self.tree.GetSelections()[0]
                self.activate(item)
            else:
                self.open_diff(sel[0])
            return
        if st is None:
            self.frame.set_status_message("No git repository here")
            return
        if name == "refresh":
            bridge.hub.refresh(st, delay=0)
        elif name == "fetch":
            bridge.fetch(st)
        elif name == "pull":
            bridge.pull(st)
        elif name == "push":
            bridge.push(st)
        elif name == "cancel":
            bridge.hub.cancel(st)

    def _on_tree_key(self, evt: wx.TreeEvent) -> None:
        code = evt.GetKeyCode()
        if code in (wx.WXK_DELETE, wx.WXK_BACK):
            self.act("discard")
        elif code == wx.WXK_SPACE:
            sel = self._selection()
            if sel and all(d.section == "staged" for d in sel):
                self.act("unstage")
            else:
                self.act("stage")
        else:
            evt.Skip()

    def _on_menu(self, evt: wx.TreeEvent) -> None:
        item = evt.GetItem()
        d = self._data(item)
        if d is None or d.kind == "info":
            return
        if not self.tree.IsSelected(item):
            self.select([item])
        menu = wx.Menu()

        def add(label: str, fn: Any) -> None:
            mi = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda e: fn(), mi)

        what = {"section": "All", "file": "File", "hunk": "Hunk", "line": "Selected Lines"}[d.kind]
        if d.kind in ("file", "hunk", "line"):
            add("Open File", lambda: self.activate(item))
            if d.section != "conflicts":
                add("Open Diff", lambda: self.open_diff(d))
            menu.AppendSeparator()
        if d.section in ("conflicts", "changes", "untracked"):
            label = "Mark as Resolved (Stage)" if d.section == "conflicts" else f"Stage {what}"
            add(label, lambda: self.act("stage"))
        if d.section == "staged":
            add(f"Unstage {what}", lambda: self.act("unstage"))
        if d.section in ("changes", "untracked"):
            add(
                f"Delete {what}…" if d.section == "untracked" else f"Discard {what}…",
                lambda: self.act("discard"),
            )
        self.PopupMenu(menu)
        menu.Destroy()

    # -- commit -----------------------------------------------------------------------------
    def _on_message_key(self, evt: wx.KeyEvent) -> None:
        if evt.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER) and evt.ControlDown():
            self.commit()
            return
        evt.Skip()

    def _on_amend(self, evt: wx.CommandEvent | None = None) -> None:
        st = self.state
        if self.amend.GetValue():
            if st is None or self.message.GetValue().strip():
                return

            def fill(msg: str | None) -> None:
                if self and self.amend.GetValue() and not self.message.GetValue().strip():
                    self._amend_prefill = msg or ""
                    self.message.SetValue(msg or "")

            self.bridge.head_message(st, fill)
        elif self._amend_prefill is not None:
            if self.message.GetValue() == self._amend_prefill:
                self.message.SetValue("")
            self._amend_prefill = None

    def set_amend(self, on: bool) -> None:
        self.ensure_built()
        self.amend.SetValue(on)
        self._on_amend()

    def focus_message(self) -> None:
        self.ensure_built()
        self.message.SetFocus()

    def commit(self) -> None:
        st = self.state
        if st is None:
            self.frame.set_status_message("No git repository here")
            return
        amend = self.amend.GetValue()

        def done(_oid: str) -> None:
            if self:
                self.message.SetValue("")
                self.amend.SetValue(False)
                self._amend_prefill = None

        self.bridge.commit(st, self.message.GetValue(), amend=amend, on_done=done)

    def show_output(self, text: str, *, error: bool = False) -> None:
        """Show (or hide, with ``""``) the output box (full git error / hook output)."""
        self._output = (text, error)
        if not self._built:
            return
        self.output.SetValue(text)
        if self._theme is not None:
            c = "diagnostic_error" if error else "foreground"
            self.output.SetForegroundColour(colour(self._theme.color(c, "#f14c4c")))
        if self.output.IsShown() != bool(text):
            self.output.Show(bool(text))
            self.Layout()
