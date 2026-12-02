# Floating editor windows: model and session format

Status: the pure core (`core/windows.py`, `core/window_session.py`), the editor areas of
the main window (`ui/editor_area.py`) and the floating window itself with its commands and
drag and drop (`ui/floating_window.py`, `ui/tab_transfer.py`, `ui/tab_drag.py`, below). The
session wiring (capture / restore, hot exit, projects) is the next step (F5).

## Model (`core/windows.py`)

A window owns one *editor area*: its tab groups, the split layout tree over them
(`core/tab_layout`) and the active group. The main window has id `MAIN` (0) and always
exists; floating windows get ids 1, 2, ... (never reused within a run). Group ids are unique
across all windows and never reused within a run (a monotonic counter). The model caps
floating windows at `MAX_WINDOWS` (16) and groups per window at `MAX_GROUPS` (16): `open_window`
returns None and `split_group` returns None beyond them (`can_open_window()` / `can_split(gid)`
let the UI grey the command out), so the UI cannot create what a session cannot restore. Tabs are opaque int keys supplied by the UI (page ids); the model only
records which group holds which tabs and in which order. Nothing here touches a widget.

- `Windows.open_window(tabs)` - a new floating window with one group; becomes the active area.
- `Windows.add_tab(tab, group)` - a new tab; `ValueError` if the tab is already in a group.
- `Windows.move_tab(tab, group, index)` - returns a `Move(tab, from_group, to_group, index)`.
- `Windows.close_window(window)` - returns the `Move` list that sends every tab of the window
  to the **main window's active group**, in display order (groups left to right / top to
  bottom, tabs in strip order), appended after the tabs already there. No prompts: buffers
  are not touched. The main window cannot be closed. The UI applies the moves.
- Area MRU: `mru()` lists window ids, most recently focused first; `active_window` /
  `active_area` is its head; `focus(window)` / `focus_group(group)` update it. Closing a
  window removes it, so the previously focused area becomes active.
- `split_group` / `remove_group` keep the layout tree and tabs consistent per window.

## Editor areas in the main window (`ui/editor_area.py`)

`MainFrame.areas` (`EditorAreas`) lists the window's editor areas: the main one (its
`notebook`, the shown workspace's, swapped with the project) and one per floating window
(`EditorArea(frame, host, notebook, window_id=n)`, registered with `areas.add`). Every area
belongs to the `MainFrame`, which keeps the commands, panes and bridges for all of them; a
host knows its area as `host.editor_area`, so `area_of(widget)` (and `move.frame_of`) finds
the area / window of any widget in it.

- The window's tab helpers cover every area: `pages()` / `views()` (main first),
  `find_view`, `area_of_view(view)`, `page_index(view)` (index in the view's **own** area's
  tabs, -1 when no shown area has it), `select_view` / `focus_view` (raises a floating
  host), `delete_page`, `_update_tab`, `open_docs`.
- The **active area** is the one focused last (`core/focus_order.FocusOrder`, the main area
  as the base that never leaves; a destroyed host is skipped). `active_view()` and
  `active_notebook()` are the active area's; new tabs (`_add_view` without `at`) open
  there. Restored tabs (lazy placeholders, `at=`) stay in the main window's tabs.
- `MainFrame.add_area(area)` registers a floating window's area: its tabs report to the
  window (`_wire_notebook`: close / page changed / tab menu / file drop), its host gets a
  `EVT_CHAR_HOOK` handler (`_on_area_key`: one key map and resolver for all areas) and an
  `EVT_ACTIVATE` handler. wx passes CHAR_HOOK on to the parent window, so the main window's
  own handler ignores keys whose window is a floating area's: a key is fed to the key map
  once, and not at all after `remove_area`.
  Activating a host (or `focus_view` on one of its tabs) calls `focus_area`, which runs the
  same refresh as a tab change (`_on_page_changed`: status, minimap / outline, Problems,
  LSP / git / review `active_changed`, `ActiveViewChanged`); deactivating it resets a pending
  chord and hides the call tips. `remove_area` makes the area focused before it active
  again. `is_active()` is true when any of the window's hosts is the active window
  (`app.active_window`, the git / review pollers).
- Status bars: a floating window gets its own (`area.status = StatusBarController(frame,
  area)`, created in the host, built-in fields only; the subsystems' fields stay in the main
  window). Each bar's per-tab fields show the current tab of **its** area; messages
  (`set_status_message`, `set_status_action`, `show_error`, the chord prompt) go to the active
  area's bar; the LSP / git / review fields go to every bar (`status_bars()`). Results about
  one tab (a save, a reload) go to the bar of the window showing it
  (`DocumentController.tell`, see [document-owner](document-owner.md)).
- Dialogs and pop-ups open over the window the user works in: `MainFrame.dialog_parent()` is
  the active area's host; `ui/dialogs` maps a `MainFrame` parent through it (`owner`), the
  quick panel is placed over it (`QuickPanel.anchor`), and the completion list is owned by
  the window showing the edited tab (`LspFeatures.popup(view)`, re-created when that window
  changes; a list owned by the main window would open behind a floating one). Dialogs
  created directly with `wx.*Dialog(frame, …)` outside `ui/dialogs` still open over the main
  window.
- The command context and the context keys come from the active area; the context key
  `floating_window` is true when it is a floating window's.
- `active_view()` guards in the LSP / git / debugger / review bridges ("only the active
  editor shows blame / hover / signature help / the status fields") mean the active area's
  editor; they stay correct because switching areas calls their `active_changed()` like a
  tab change does (the blame of the previous area's tab is hidden).
- Titles: every window's title follows **its own** current tab (`MainFrame._update_titles`,
  `FloatingWindow.update_title`); the main window no longer shows a floating window's file.
- The find panel is one widget; the find commands (`find.show`, `find.show_replace`,
  `find.in_files`) move it into the active area's window first (`MainFrame.dock_find_panel`:
  `Reparent` into the floating window's panel below its tabs, or back into the main
  window's centre). A floating window that closes hands it back, closed.
- Plugin API (open, F6): `Window.groups()` / `active_group()` / `focus_group` still mean
  the main window's tab groups (`wx_api`), while `View.activate` already finds a tab in any
  area. To decide for API 1.4: either the floating areas' groups belong to the owner
  `Window` (one list, `TabGroup.window` telling them apart) or each floating window is its
  own `Window`.
- A new floating status bar is seeded with the main bar's LSP / git / review texts
  (`FloatingWindow.seed_status`; `set_*_status` only writes on change). A bar whose area has
  no editor tab clears only the per-tab fields, never those three.
- Keys typed into a floating window's editor: `tests/ui/test_floating_window.py` sends a
  CHAR_HOOK from the editor up the real parent chain (fed to the key map once, the command
  runs in that window) and, as a `gui_focus` test, types for real with
  `wx.UIActionSimulator` (skipped when the window cannot get the focus).
- Workspace switching (`close_all_silently`, `park_workspace`) still only touches the main
  area: floating windows follow the project in the session step (F5).

## The floating window (`ui/floating_window.py`)

`FloatingWindow(wx.Frame)` is owned by the `MainFrame` (`parent=frame`, a normal frame: its
own taskbar entry, not kept above the main window; destroyed with it). It holds a panel with
an `EditorTabs` (+ the find panel's slot) and its own `StatusBarController`; its
`EditorArea(frame, win, notebook, window_id=n)` is registered with `add_area`. Its theme
follows through `frame.ext.on_theme` (tab bar colours, background).

Contract with the session step (F5), on `MainFrame`:

- `create_floating_window(*, rect=None, window_id=None, activate=True) -> FloatingWindow`:
  creates it, registers the area, seeds the status bar, shows it (`floating_window.present`;
  the GUI tests replace it with their quiet `show`) and makes it the active area. With
  `activate=False` (session restore, a resumed project) it is shown with
  `ShowWithoutActivating` (no `Raise`) and the active area does not change. `rect` = a
  `wx.Rect` or `(x, y, w, h)` in screen pixels, used as given when its title bar is
  reachable, else kept reachable by `core.screen.fit_on_screen` over the displays' client areas
  (`floating_window.place`); default: cascaded from the active window (`default_rect`).
  Ids: the next one by default, never reused within a run; an explicit id must be free
  (`ValueError`); beyond `core.windows.MAX_WINDOWS` (16) floating windows `RuntimeError`
  (`can_create_floating_window()` tells first).
- `close_floating_window(win, *, move_tabs_to_main=True) -> bool` (True: the window went):
  with True every tab goes to the main window's active group in display order (the
  window's current tab selected there), no questions, each tab on its own: a tab that
  cannot move (an exception, or `transfer` returning None) stays, the window stays open
  and an error is shown - unsaved text is never destroyed. With False the tabs are closed
  silently (`_teardown_view` + `SetSavePoint`: `BufferClosed` is emitted) for a caller
  that kept them (a parked project). Then the find panel is handed back, the area removed,
  the frame destroyed. A window whose area is **not registered** (a parked project's)
  never gives its tabs to the shown project: empty, it is just taken down; with tabs, only
  `move_tabs_to_main=False` takes it down (True: refused, logged, False returned). The
  close button (`EVT_CLOSE`) calls it with True. While the main window closes, the
  floating windows' tabs are dropped (the session captured them first, F5).
- `floating_windows()`: the open ones, oldest first.
- A floating window **closes by itself** one dispatcher turn after its last tab left, but
  only once it has had a tab (`had_tabs`): a window created empty for a session restore is
  not closed under the caller. The check runs on every page change (`_on_page_changed`)
  and skips hidden windows and windows whose area is not registered (parked).
- Shown again (`EVT_SHOW`, a resumed project) or activated, a floating window re-seeds its
  status bar's LSP / git / review fields and refreshes its title: neither is written while
  its area is not registered.

macOS: the frame has no menu bar; `ui/menus.py` makes the main menu bar the common one
(`wx.MenuBar.MacSetCommonMenuBar`) and the floating frame binds `EVT_MENU` /
`EVT_MENU_OPEN` to the main window's `MenuController` (commands run for the active area).
Not verified on a Mac yet (macOS runs only on release tags); whether wxOSX delivers the
menu events to the floating frame or to the main frame is to be checked in the click test
(either way a command runs once).

## Moving tabs between windows (`ui/tab_transfer.py`)

`move(frame, page, target, *, group=None, index=None, side=None, select=True)` moves a tab of
any area into `target` (an `EditorTabs`): group `group` at `index`, or a new group on `side`
of `group` (`EditorTabs.add_group`). Within one tab area the page itself moves. Otherwise:

| tab | how it moves |
|---|---|
| editor (`EditorPage`) | `move_view` (new view of the same document; its Markdown / plugin preview from `session_state`); a Goto Anything preview tab becomes a normal tab (`keep_preview`) |
| diff (`DiffTab`) | re-created from `controller.source` + the tab's `RepoState`; `layout` and `ignore_whitespace` copied before `start()`; the cursor row's line revealed (`cursor_line`); the rest of the page state (selection, an open comment composer / draft) starts over |
| Documentation (`DocsPage`) | re-created: `adopt_history` (current page + fragment, Back / Forward, the What's new text) |
| restored, not built (`TabPlaceholder`) | `LazyTabs.realize(ph, then)` builds it (file read off the GUI thread), then it moves; nothing when the build fails |
| other (Claude Code proposal `DiffPage`) | `movable()` is False: stays |

`transfer` is the synchronous part for built pages and returns the page now showing the tab;
it returns None for a page that is no longer a tab of any registered area (e.g. a restored
tab moved twice before it was built: the second move finds the first one's retired page).
A new group made for the move (`side`) is pruned again when the move fails.
`to_new_window(frame, page, rect)` (tab menu and drag) opens the window and moves the tab;
when the move fails the window is closed again and an error shown.

Commands: `tab.move_to_new_window` (not for the only tab of a floating window, not beyond
the limit; the new window is cascaded from the tab's window) and `tab.move_to_main_window`
(only for a floating window's tab; raises the main window), in the tab menu (clicked tab,
`CommandContext.target`), the View menu and the palette (active tab); `tab_ops.can_move`.

## Dragging tabs between windows (`ui/tab_drag.py`)

Every `EditorTabs` of the window has `drag_router = frame.tab_drag` (set in
`_wire_notebook`); the tab bar's drag reports (`drag_motion` / `drag_drop` / `drag_cancel`)
go there. The bar keeps the mouse captured, so positions outside its window arrive too.
`TabDrag.area_at(pt)` is the tab area under the point among the shown areas (windows
overlapping: the top-most one, `wx.FindWindowAtPoint`); its own area: the in-window logic
as before (`local_drop`); another area: `drop_target` (accepts a foreign page) marks it
there and `tab_transfer.move` runs on drop; no area and outside every window (`outside`): a
new floating window at the drop point (title bar under the mouse, `GRAB`), or, for the only
tab of a floating window, that window moves there. A tab that cannot move is not marked over
other windows. Cancel (capture lost) clears the marker wherever it is.

## Session format: `misc["windows"]`

`session.json` keeps `"version": 1`. The top-level `groups`, `layout`, `active_group` stay the
**main window's**. Floating windows are an optional list in the free-form `misc` object; the
key is absent when there are none (files without floating windows stay byte-identical).

```json
"misc": {
  "windows": [
    {
      "x": 10, "y": 20, "width": 800, "height": 600, "maximized": false,
      "groups": [ { "tabs": [ <ViewState> ... ], "active": 0 } ],
      "layout": 0,
      "active_group": 0
    }
  ]
}
```

- Geometry keys are those of `WindowGeometry` (`x`, `y`, `width`, `height` in screen pixels,
  `maximized`). `width` / `height` must be > 0; `maximized` defaults to false. For a
  maximized window the rectangle is the restore size.
- `groups`: same shape as the session's `groups` (`GroupState`, tabs are `ViewState`).
  At most 16 per window; saving writes only the first 16 (with the layout restricted to
  them), loading keeps the first 16. Entries that are not objects are skipped on load, which
  shifts the indices of the groups after them: the saved `layout` then no longer matches and
  the row fallback below applies.
- `layout`: the `tab_layout.to_json` form over group **indices** `0..len(groups)-1`, each
  exactly once: a leaf is the integer index, a split is
  `{"orientation": "horizontal"|"vertical", "ratios": [...], "children": [...]}`.
- `active_group`: index into `groups`, clamped.
- Order of the list = window order; ids are assigned on restore. At most 16 windows, on save
  as well as on load.
- `misc["active_window"]` (optional integer, next to `windows`): the window that had the
  focus. 0 = the main window, `n` = the n-th entry of `misc["windows"]` (1-based). Absent,
  -1, not an integer, out of range, or pointing at a dropped window = the main window (never
  an error). Only written when a floating window is active. The rest of the area MRU is not
  saved.
- Where the main window's layout lives: its split tree is `misc["tab_layout"]` (existing, see
  [editor-tabs](editor-tabs.md#session)), while each floating window carries its own layout
  inline in its object. The two forms are deliberately different: the main window's
  top-level keys are older than this feature and stay as they are.

### Strict parsing (`parse_windows`, never raises)

A window is dropped with a log line when it is not an object, has no valid geometry, or has no
tabs. `misc["windows"]` that is not a list is ignored. A broken layout (unknown orientation,
repeated / missing / out-of-range group, bad nesting, a ratio too large for a float) is replaced by one row of the groups
(no tab is lost); bad group entries are skipped; `active_group` is clamped. Windows beyond the
cap are dropped.

### Older builds

An older build ignores `misc["windows"]`: it loads only `groups`. Hot-exit buffers of tabs
that live only in a floating window are not referenced there, so `SessionStore._recover_orphans`
brings them back as `recovered-<id>` untitled tabs in the last main group (test:
`test_old_build_recovers_buffers_of_floating_windows`). Clean file tabs of floating windows
are simply not reopened by the old build. A newer build must load the buffers of floating
tabs too (the session wiring step, F5) so they are not treated as orphans.

F5 must also **de-duplicate**: after a downgrade-then-upgrade (an old build saved the session
with the buffer as a recovered main tab, a newer build's file still lists it in a floating
window, or the other way round) the same `buffer_id` can appear both as a recovered main tab
and in a floating window. When restoring, keep each `buffer_id` once (prefer the floating
window's entry and drop the recovered `recovered-<id>` main tab).

### Monitor fit

`window_session.fit_geometry(geometry, areas, primary)` wraps `core/screen.fit_on_screen`:
a window whose title bar is reachable on a connected display is kept as is (partly off-screen
is fine), otherwise it is moved to the primary display (shrunk if larger). `maximized` is
preserved. `areas` are the display client rectangles; DPI is not involved (screen pixels).
