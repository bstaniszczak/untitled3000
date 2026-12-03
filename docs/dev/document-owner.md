# Document owner: per-buffer state off the view

Status: step F2 of floating editor windows ([floating-windows](floating-windows.md)). The
owner (`core/document.py`), every subsystem's `view_moved(old, new)` and `move_view`
(`ui/editor/move.py`) exist; the floating windows' commands and tab drags call `move_view`
through `ui/tab_transfer.py` (F4).

## Why

A tab that moves to another window never reparents its editor widget. It becomes a **new**
`EditorView` on the **same Scintilla document**, and the old view is destroyed. Scintilla keeps a
document (text, undo history, save point, markers, indicators, annotations, margin text, fold
levels, lexer state, tab width / indent / use tabs, EOL mode, read-only flag) apart from its
views (selections, scroll position, which folds are closed, zoom, style definitions, marker /
indicator *definitions*, margin widths, mouse dwell time, mod event mask). Everything we keep
next to the text must follow the document, not the widget.

## DocumentOwner (`core/document.py`, no wx)

| field | meaning |
|---|---|
| `buffer` | the `Buffer` (path, format, disk state, plugin state) |
| `journal` | `UndoJournal`, the mirror of Scintilla's undo history (hot exit) |
| `change_counter` | +1 per modification; save snapshots, LSP stamps, caches compare it |
| `restored_dirty` | hot-exit text without a save point |
| `journal_paused` | loading / replaying: modifications are not recorded |
| `lsp_doc` | `ui.lsp.bridge.ViewDoc`: the document open on its language servers |
| `git_doc` | `ui.git.bridge.GitDoc`: index base, line changes, conflicts, blame cache |

`EditorView(parent, buffer, owner=None)` creates an owner, or with `owner=` shares the owner's
Scintilla document (`SetDocPointer(owner.view.GetDocPointer())`, which adds a reference: no
copy, no manual `AddRefDocument`). `view.journal`, `view.change_counter`, `view.lsp_doc` and
`view.git_doc` stay as view properties that delegate to `view.owner`, so callers did not change.

Scintilla sends every modification to **every** view of the document. Only the owner's first
attached view (`owner.view`, `owner.records(view)`) increments the counter and feeds the
journal. Otherwise two views would record each edit twice. Per-operation flags (`_text_batch`,
`_collect_changes`) stay on the view: the view running the operation also receives every
notification.

`core.document.live_view(view)` resolves a captured view to the view that shows its document
now (itself, the view its tab moved to, or None once closed). Timers and async results that
captured a view use it: the git gutter / base / blame callbacks, the git repository lookup,
the LSP project-root lookup, the save / reload / fresh-load recheck callbacks of
`ui/documents.py`, the outline refresh and symbol requests, and the once-per-turn repaints
(LSP diagnostics, debugger markers, plugin margins; keyed by the document). A result never
lands on a retired view (it shows an empty document of its own).

Such a result is also *reported* where the tab is now: `DocumentController.window_of(view)`
is the window whose editor area shows the view (`ui/editor_area.area_of`), and
`tell(view, …)` / `tell_error(view, …)` write to that area's status bar (a floating window's
own bar). A save finishing after the tab moved updates the title, status fields and status
message in the destination window and calls its `lsp` / `git` / `debug` `saved()` and
`diffview.file_saved`; a reload, the lossy-encoding note, a failed save / reload / Reopen as
Text and "deleted on disk" do the same. Retitling (`_update_tab`) always goes through
`window_of(view)`.

## Audit: where per-tab state lives today

Classes: **buffer** = belongs to the document, moves with the owner; **copy** = per-view, copied
to the new view on a move; **view** = per-view, re-created for the new view (handlers, style
definitions); **page** = per-tab page state outside the editor widget.

| state | where | class | move plan |
|---|---|---|---|
| undo journal, change counter, restored-dirty, journal pause | `EditorView` | buffer | **done**: on the owner |
| LSP `ViewDoc` (project, uri, language) | `view.lsp_doc` | buffer | **done**: on the owner; `LspBridge.view_moved` re-hooks `on_text_changed`, hover, indicator styles; `LspHub.doc_moved` swaps the view in `proj.views` / `proj.docs` (no didClose / didOpen) |
| LSP hover binding, dwell owners, `hover_bound` | view | view | `features.view_detached(old)` / `view_attached(new)` (done in `view_moved`) |
| diagnostics indicators | Scintilla document | buffer | stay; styles re-defined on the new view |
| `extra_marks` (extra store squiggles painted) | view | copy | copy before `LspBridge.view_moved` |
| `GitDoc` (base, changes, conflicts, blame cache, timers) | `view.git_doc` | buffer | **done**: on the owner; `GitBridge.view_moved` re-binds the MODIFIED handler, re-defines the markers (`reconfigured`); timers resolve `live_view` |
| git gutter markers, conflict highlights, blame annotation | Scintilla document | buffer | stay |
| `GitBridge._blame_view` | bridge | view | swapped in `view_moved` (done) |
| debugger `_ViewHook` (margin / dwell / zoom handlers, icon size) | `view.debug_doc` | view | **done**: `DebugBridge.view_moved` = `detach(old)` + `attach(new)` (detach does not clear markers); breakpoints live in the store by path |
| forge `ReviewDoc` (threads, anchors, margin keep, handlers) | `ForgeBridge.docs[id(view)]` | view (+ document anchors) | **done**: `ForgeBridge.view_moved` re-keys it, re-binds the margin / zoom handlers (they know the doc), `decor.define`, resets `margin_keep`, invalidates a running mapping, `update_view(new)` |
| forge `PatchTab` (a change request's diff tab) | `ForgeBridge.patches[id(view)]` | buffer | **done**: re-keyed, `tab.view = new` |
| outline symbols cache | `SymbolSource._cache / _pending / _parsed` | buffer (cache) | **done**: keyed by the owner; results go to `live_view` |
| Markdown preview key of an untitled tab | `preview.py` | buffer | **done**: `untitled:{buffer.id}` |
| plugin `View` handle | `WxView._ed` | buffer | **done**: resolves `live_view`, equal / hashed by the owner: a plugin's handle survives a move |
| plugin view events (debounced `text_changed`, throttled `caret_moved`) | `ViewEvents._hooks / _due / _caret_*[id(ed)]` | view | **done**: `ViewEvents.view_moved` unhooks old, hooks new, carries pending events over |
| plugin margin marks (`_u3k_plugin_margins`) | attribute on the view | buffer model + view hooks | **done**: `margins.view_moved` moves the `Marks`, `track(new)`, full repaint; the old view's attribute is cleared |
| plugin annotations (`_u3k_plugin_annotations`) | attribute on the view | buffer | **done**: `decor.view_moved` moves them, `reapply(new)` |
| plugin highlight indicators | ranges: document; definitions: per view | buffer + view | **done**: `RuntimeDecorations.view_moved` (`rt.decorations`) re-defines them in the new view (it remembers style and colour), swaps `_decorated` / `_carets` |
| plugin per-tab state | `buffer.plugin_state` | buffer | already on the buffer |
| selections + main, Ctrl+D / Ctrl+U state (`_sel_state`) | Scintilla view / view | copy | `selections()` / `set_selections`; copy `_sel_state` |
| scroll (first visible doc line, x offset) | Scintilla view | copy | as `workspace.apply_view_state` |
| closed folds | Scintilla view (contraction state) | copy | `workspace.folded_lines` + `ToggleFold` |
| zoom (`_font_delta`, `GetZoom`) | view | copy | copy before `configure` |
| `overrides` (view-local settings) | view | copy | copy before `configure` |
| `is_preview` (Goto Anything) | view + `MainFrame._preview_view` | copy | copy; swap the frame's reference |
| `_selection_active`, `_menu_shown_at`, `_dwell_owners` | view | view | fresh |
| `on_*` callbacks | view | view | `MainFrame.wire_view(new)`; cleared on the old view |
| minimap | one per window, `SetDocPointer` on the active editor | view | follows the active view of its window |
| conflict bar (label, Reload / Keep / Diff callbacks capturing the view) | `EditorPage` | page | `DocumentController.show_conflict_bar(new)` when `buffer.conflict` |
| preview (Markdown / plugin web view), tab toolbars | `EditorPage` | page | `previews.session_state()` → `restore()` on the new page; toolbars `sync()` on configure |
| lazy tab placeholder (no view yet) | `TabPlaceholder` | page | built first (`LazyTabs.realize`), then moved (`ui/tab_transfer.py`) |
| find panel (`_highlighted`, `_scope_view`, `_searched`, `_kept_active`) | find panel | view | **done**: `FindPanel.view_moved` re-points them within a window; to another window it clears the highlights and drops them |
| outline pane (`OutlinePane.view`) | source window | view | re-attached after the move (never the retired view's empty text) |
| completion popup, signature tip, LSP hover (`_hover_view`, `_sig`) | LSP features | view | dismissed by `view_detached(old)` |

`id(view)` dictionaries in `ui/` today: `ForgeBridge.docs` / `patches`, `SymbolSource` caches,
`ViewEvents`, dispatcher coalescing keys (`("lsp-diag", id(view))`, `("debug-repaint", ...)`,
`("plugin-margins", ...)`, `("lsp-refilter", ...)`: harmless, a dead view's job is skipped).

## Moving a view (`ui/editor/move.py`)

`move_view(view, target, *, src_frame=None, dst_frame=None, group=None, index=None,
select=True)` returns the new view. The **source** window (default: the old page's frame)
hands the document over (its bridges' `view_moved`, find panel, Goto Anything preview,
minimap, outline); the **destination** window (default: `target`'s top-level frame) builds
the page and wires the new view. Within one window both are the same.

1. Capture the old view's per-view state (selections, `_sel_state`, scroll, x offset, closed
   folds, zoom, `overrides`, `is_preview`, `extra_marks`) and the page state (preview session
   state, conflict).
2. Create the new page in the target `EditorTabs` with `owner=old.owner` (built there: never
   reparented); copy `overrides` and the font zoom, `configure`, then apply folds, Scintilla
   zoom, selections (+ Ctrl+D / Ctrl+U state), scroll and x offset.
3. `owner.detach(old)`: the new view records from now on and `live_view` finds it.
4. Hand the subsystems over: `lsp.view_moved`, `git.view_moved`, `debug.view_moved`,
   `forge.view_moved`, `plugins.ui.view_moved`, `find_panel.view_moved` (source window);
   the Goto Anything preview reference and the minimap follow; the old page's preview is
   disposed; `dst.wire_view(new)`; re-show the conflict bar; restore the preview session
   state on the new page; re-attach the outline.
5. Clear the old view's callbacks, give it an empty document of its own
   (`SetDocPointer(CreateDocument())` + `ReleaseDocument`) so it no longer receives the shared
   document's notifications, take its page out of its notebook and destroy it one dispatcher
   turn later (`post_alive`: the move may start inside one of its event handlers).

Never call a subsystem's `detach` on the old view during a move: it would clear document data
(gutter marks, diagnostics) and, for the LSP, close the document on the servers.

## Tests

Without windows: `tests/core/test_document_owner.py` (owner, recording view, `live_view`),
`tests/ui/test_lsp_hub_docs.py` (`doc_moved`), `tests/ui/test_plugin_view_events.py`
(`view_moved`), `tests/ui/test_plugin_view_handle.py` (a plugin's handle follows the
document). GUI: `tests/ui/test_move_view.py` (shared document and history, edits recorded once,
the old view lets go, per-view state copied, save after a move, another tab area, plugin
handle, close, hand-overs on the source window, outline, find panel) and
`tests/ui/test_move_view_async.py` (a save / reload finishing after a move; a save reported
in the window the tab moved to).

## Later: one document in two windows

Excluded for 0.7.0, but the owner prepares it: a second live view only needs its own hooks.
Open points then: `on_text_changed` is per view (two attached views would send each edit to
the servers twice; route it through the recording view), and closing one of two views must
not clear `lsp_doc` / `git_doc` (reference counting on the owner).
