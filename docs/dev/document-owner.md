# Document owner: per-buffer state off the view

Status: step F2 of floating editor windows ([floating-windows](floating-windows.md)). The
owner (`core/document.py`) and the LSP / git hand-over exist; nothing moves a view yet.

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
the LSP project-root lookup.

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
| debugger `_ViewHook` (margin / dwell / zoom handlers, icon size) | `view.debug_doc` | view | `debug.detach(old)` + `debug.attach(new)` (detach does not clear markers); breakpoints live in the store by path |
| forge `ReviewDoc` (threads, anchors, margin keep, handlers) | `ForgeBridge.docs[id(view)]` | view (+ document anchors) | re-key to the new view, re-bind margin / zoom handlers, `decor.define`, reset `margin_keep`, cancel a running mapping (`gen += 1`, `mapping = False`) and `update_view(new)` |
| forge `PatchTab` (a change request's diff tab) | `ForgeBridge.patches[id(view)]` | buffer | re-key, `tab.view = new` |
| outline symbols cache | `SymbolSource._cache / _pending / _parsed[id(view)]` | buffer (cache) | key by the owner (or accept one recompute) |
| Markdown preview key of an untitled tab | `preview.py`: `untitled:{id(view)}` | buffer | `untitled:{buffer.id}` |
| plugin `View` handle | `WxView._ed` | buffer | hold the owner, resolve `owner.view`, compare by owner: a plugin's handle survives a move |
| plugin view events (debounced `text_changed`, throttled `caret_moved`) | `ViewEvents._hooks / _due / _caret_*[id(ed)]` | view | unhook old, hook new, carry a pending `text_changed` over |
| plugin margin marks (`_u3k_plugin_margins`) | attribute on the view | buffer model + view hooks | move the `Marks` object, `hooked = False`, `styles_defined = 0`, `widths = {}`, `track(new)`, repaint; clear the attribute on the old view |
| plugin annotations (`_u3k_plugin_annotations`) | attribute on the view | buffer | move the object, `reapply(new)`; clear on the old view |
| plugin per-tab state | `buffer.plugin_state` | buffer | already on the buffer |
| selections + main, Ctrl+D / Ctrl+U state (`_sel_state`) | Scintilla view / view | copy | `selections()` / `set_selections`; copy `_sel_state` |
| scroll (first visible doc line, x offset) | Scintilla view | copy | as `workspace.apply_view_state` |
| closed folds | Scintilla view (contraction state) | copy | `workspace.folded_lines` + `ToggleFold` |
| zoom (`_font_delta`, `GetZoom`) | view | copy | copy before `configure` |
| `overrides` (view-local settings) | view | copy | copy before `configure` |
| `is_preview` (Goto Anything) | view + `MainFrame._preview_view` | copy | copy; swap the frame's reference |
| `_selection_active`, `_menu_shown_at`, `_dwell_owners` | view | view | fresh |
| `on_*` callbacks | view | view | wired by the frame (`_add_view` wiring, to be factored out) |
| minimap | one per window, `SetDocPointer` on the active editor | view | follows the active view of its window |
| conflict bar (label, Reload / Keep / Diff callbacks capturing the view) | `EditorPage` | page | re-show for the new view when `buffer.conflict` |
| preview (Markdown / plugin web view), tab toolbars | `EditorPage` | page | `previews.session_state()` → `restore()` on the new page; toolbars `sync()` on configure |
| lazy tab placeholder (no view yet) | `TabPlaceholder` | page | move the placeholder itself, or realise it first (F4) |
| find panel scope (`_scope_view`, `_searched`) | find panel | view | follows the active view; stale entries compare the view |
| completion popup, signature tip, LSP hover (`_hover_view`, `_sig`) | LSP features | view | dismissed by `view_detached(old)` |

`id(view)` dictionaries in `ui/` today: `ForgeBridge.docs` / `patches`, `SymbolSource` caches,
`ViewEvents`, dispatcher coalescing keys (`("lsp-diag", id(view))`, `("debug-repaint", ...)`,
`("plugin-margins", ...)`, `("lsp-refilter", ...)`: harmless, a dead view's job is skipped).

## Moving a view (`move_view`, planned)

1. Capture the old view's per-view state (selections, `_sel_state`, scroll, x offset, closed
   folds, zoom, `overrides`, `is_preview`, `extra_marks`) and the page state (preview session
   state, conflict).
2. Create the new page in the target `EditorTabs` with `owner=old.owner`; copy `overrides` and the
   zoom, `configure`, then apply selections / folds / scroll.
3. `owner.detach(old)`: the new view records from now on and `live_view` finds it.
4. Hand the subsystems over: `lsp.view_moved`, `git.view_moved`, debug detach + attach, forge,
   plugins (view events, margins, annotations); wire the frame callbacks; re-show the conflict
   bar; restore the preview.
5. Clear the old view's callbacks, give it an empty document of its own
   (`SetDocPointer(CreateDocument())` + `ReleaseDocument`) so it no longer receives the shared
   document's notifications, take its page out of its notebook and destroy it one dispatcher
   turn later (`post_alive`: the move may start inside one of its event handlers).

Never call a subsystem's `detach` on the old view during a move: it would clear document data
(gutter marks, diagnostics) and, for the LSP, close the document on the servers.

## Later: one document in two windows

Excluded for 0.7.0, but the owner prepares it: a second live view only needs its own hooks.
Open points then: `on_text_changed` is per view (two attached views would send each edit to
the servers twice; route it through the recording view), and closing one of two views must
not clear `lsp_doc` / `git_doc` (reference counting on the owner).
