# Floating editor windows: model and session format

Status: the pure core (`core/windows.py`, `core/window_session.py`) and the editor areas of
the main window (`ui/editor_area.py`, below). No floating window exists yet; the window
frames, drag and drop and the session wiring come in later steps.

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
- Not yet: the main window's title follows the active editor of any area, and the find
  panel lives in the main window (it searches the active editor). The floating window
  itself (title, find panel, menus on macOS) is the next step.
- Plugin API (open, F6): `Window.groups()` / `active_group()` / `focus_group` still mean
  the main window's tab groups (`wx_api`), while `View.activate` already finds a tab in any
  area. To decide for API 1.4: either the floating areas' groups belong to the owner
  `Window` (one list, `TabGroup.window` telling them apart) or each floating window is its
  own `Window`.
- For the floating window (F4): a new floating status bar starts empty, so it must be
  seeded with the current LSP / git / review texts (`set_*_status` only writes on change);
  and the CHAR_HOOK routing needs a test with a key typed into a real floating window's
  editor (the area tests post synthetic events on the host).
- Workspace switching (`close_all_silently`, `park_workspace`) still only touches the main
  area: floating windows follow the project in the session step (F5).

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
