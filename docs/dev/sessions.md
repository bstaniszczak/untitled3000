# Sessions, hot exit and the undo journal

## Where things live

- `core/session.py` — wx-free model (`Session`, `ViewState`, …) and `SessionStore`, which
  writes `<data>/sessions/<slug>-<hash>/` atomically (details in its module docstring) and,
  for projects, `session.json` into `<project>/.untitled/local/` (below).
- `core/project_state.py` — where a project's local state lives (`LocalState`), the
  self-ignoring folder, signing, the two-copies rule, rebasing and sanitising (below).
- `ui/workspace.py` — `capture()` turns the window into a `Session` + dirty buffer texts +
  undo histories (GUI thread, cheap); `WorkspaceManager` saves them in the executor
  (autosave every `session.autosave_seconds`) or synchronously on close / project switch,
  and `restore()` rebuilds tabs (lazily, see below).
- `ui/lazy_tabs.py` — `TabPlaceholder` (a restored tab without an editor) and `LazyTabs`
  (`frame.lazy`): materialisation, hot-exit realisation, dropping vanished files.
- `ui/project_open.py` — `ProjectOpener` (`frame.opener`): project.json and the ignore
  rules are read off the GUI thread, then the file tree / index / git appear.
- `core/undo_journal.py` + `EditorView` — the undo history that survives hot exit.

Per dirty buffer the store keeps `buffers/<id>.txt` (current text, UTF-8), `<id>.json`
(encoding / BOM / EOL to save with) and optionally `<id>.undo` (history, JSON). The `<id>`
is `Buffer.session_id`: `b` + a random UUID, unique across processes (a per-process counter
let two editors overwrite each other's buffers). A store deletes only buffer files **it**
wrote or loaded and no longer needs, never another process's; temp files of an interrupted
write only when older than `STALE_TEMP_S`. A buffer file nobody references (another
process's, a crash between writes) comes back as a recovered untitled tab on the next load.
A buffer that is not valid UTF-8 is restored with replacement characters, its exact bytes
kept in `<session>/<id>.txt.bak`.

The `<hash>` is of `core.paths.path_key(root)`: `normalize_path` (absolute, normalised, and
WSL paths in the canonical `\\wsl.localhost\<distro>\…` form — `\\wsl$\…`, forward slashes
and `\\?\UNC\…` map to it), case-folded on Windows. When a spelling's key changes (so far:
`\\wsl$` roots, once canonicalisation came in), `SessionStore.adopt_legacy_keys()` renames
the old folder at startup (`ui/app.py`, fed with the recent-projects file and the global
state as stored) — never over an existing session, so hot-exit buffers are not lost.

## The session in the project (`.untitled/local/`, 0.7.1)

```
<project>/.untitled/local/.gitignore               "*" — the folder ignores itself
<project>/.untitled/local/session.json             the project's session document
<project>/.untitled/local/plugin-storage/<p>.json  plugins' project storage (trusted only)
<project>/.untitled/local/history/                 reserved: local history (later)
<data>/sessions/<key>/buffers/…                    hot-exit buffers + undo — unchanged
<data>/sessions/<key>/session.json                 no-project window; projects that
                                                   cannot hold their own; older versions
<data>/project-state.key                           the signing key (never in a project)
```

- **Where** (`LocalState.session_file`): a project folder holds its session when it is
  *eligible* — `classify_path(root) == "local"` (not a share, WSL, a mapped network drive:
  the layout keeper saves often) and not `is_broad_folder` (drive root, home) — and no write
  into it failed in this run. Pure string checks: safe on the GUI thread.
- **Write** (`SessionStore._write_doc`, in the executor or on close): `ensure_local_dir`
  (creates the folder and its `.gitignore` when missing; an existing `.gitignore` is left
  alone), the document gets `"buffers_key"` (the `<key>` its buffers went to) and
  `"signature"` (HMAC-SHA256 of the canonical JSON with the per-installation key), atomic
  write, then `<data>/sessions/<key>/session.json` is removed — that completes the move from
  older versions. `OSError` → `LocalState.failed(root)` (one log line, sticky for the run) and
  the data copy is written instead. Buffers are written first, garbage-collected after, as
  before: the "a store deletes only buffer files it wrote or loaded" guarantee is unchanged.
- **Read** (`SessionStore._read_session`, GUI thread at restore — a small local file, no
  `stat`): both copies are read (`load_json`, corrupt / unknown-version files quarantined as
  before); **the newer `saved_at` wins, the project's on a tie** (`project_state.choose`). The
  data copy is newer only after a fallback write or when an older editor saved meanwhile — in
  both cases it holds the latest tabs, and its hot-exit references are the live ones.
- **Moved / renamed / copied folder**: the document's `project_root` differs from the root it
  was found in → tab paths below the old root are rebased (`project_state.rebase`, also in
  floating windows); buffers missing under the new key are read from `buffers_key`'s folder
  (also `load_history`). Those files are never deleted by the new key's store (the original
  folder may still exist and need them); restored tabs get new buffer ids, so the next save
  writes them under the new key. Leftover: the old key's buffer files stay until that path is
  opened again (then they come back as recovered tabs).
- **Foreign sessions**: a project copy whose signature does not verify (committed into a
  repository, copied from another computer, the key file lost) in a folder that is **not
  trusted** goes through `project_state.sanitize_foreign` before anything reads it:

  | restored | skipped |
  |---|---|
  | tabs of files inside the project (after rebasing), untitled tabs, carets, scroll, folds, syntax | `pane_layout` → the user's global default layout (a shown terminal pane starts a shell with `terminal.start_on_show`; plugin panes start their plugin) |
  | tab groups and their layout (`tab_layout`) | `debug` (breakpoint conditions / log messages, watches, last launch configuration) |
  | floating editor windows (geometry clamped to the screens as always) | `web_panes`, `tree_views` (plugin page / tree state) |
  | sidebar visibility, width, expanded folders (relative, no `..`) | per tab `plugin_state` and `preview` |
  | hot-exit text of the user's own buffers | tabs outside the project (a UNC path would authenticate to a server); one with unsaved text becomes a `recovered-<id>` tab |
  | | `buffers_key` (could point at another project's unsaved text), unknown `misc` keys |

  What the session can trigger otherwise was audited: terminals, Claude Code tabs and debug
  sessions are not in the session (terminals start from the pane, debug sessions from a
  command that asks for trust); web-view tabs are not saved; run configurations live in
  `launch.json` (trust-gated). The next save writes (and signs) the sanitised state only.
  A trusted folder, or a session signed by this installation, restores in full — as sessions
  in the data folder always did.
- **Never touched**: a separate editor (`NullSessionStore`) reads and writes nothing, neither
  in the data folder nor in the project. Two owners of one project write the same file
  atomically; the newer save wins, buffers are safe as before.
- **Older editors** opening a moved project find no `session.json` in the data folder: an
  empty session, their unsaved texts as recovered tabs; when they save, their (newer) copy is
  read by this version and moved again.
- The editor's own writes never reach the tree / index / search / watchers:
  `.untitled/local` is a built-in ignored path (`core/ignore.BUILTIN_PATHS`), the Files tree
  hides it, and `project.json`'s watcher compares the exact file.

Tests: `tests/core/test_project_state.py` (incl. a real `git init`),
`tests/core/test_session_local.py`, `tests/services/test_plugin_storage.py`,
`tests/ui/test_project_local_state.py` (GUI).

## Single instance

Two processes on the same session would restore the same tabs and overwrite each other's
hot-exit buffers, so one process per user and data folder owns the session:

- `__main__.main` → `services.single_instance.start()` right after logging is set up and
  **before `wx` is imported**: claim the instance (`platform.claim_instance`), or send the
  command line (absolute paths, `core/instance.py`) to the owner and exit 0 (the hand-over
  costs a few milliseconds). `--bench-startup` / `--self-test` never hand over.
- The owner serves requests once its window is up (`__main__._serve_instance` →
  `ui/instance_requests.py`): paths are classified off the GUI thread, the work is posted
  through the `Dispatcher`, a folder goes through `open_folder` (the current project is
  parked, as with Open Folder), files through `open_files`, then the window is raised. A
  window that is closing answers `closing` (the sender retries and becomes the owner once
  that process ends); the server is closed right after the main loop.
- **Separate editors** (`--new-instance`, or the owner did not answer in time / refused):
  `Application(separate=True)` uses a `NullSessionStore` — it never reads, writes or deletes
  anything under `sessions/` — `WorkspaceManager.hot_exit()` is False (modified tabs are
  asked about on closing), the last project is not restored and `remember_window` does not
  write the app-wide state. A status bar message says why it runs separately.
- Backstop: even two owners of the same session (another logon session of the same user, a
  platform without an endpoint) no longer lose text — buffer ids are random and a store
  deletes only its own files (below).

## Leaving a project, closing the window

- `WorkspaceManager.switch` saves the workspace it leaves in the background and **parks**
  it (`WarmWorkspace`, `session_saved = None` until the save is done). `_evict` frees parked
  workspaces beyond `projects.keep_warm` only when `_may_free`: their session is on disk
  (`session_saved`), and without hot exit no tab has unsaved changes. A failed background
  save leaves the workspace parked (status bar error) — its text is never freed unsaved.
- `MainFrame._keep_unsaved_for_close` runs before anything else on closing: it waits for
  background saves (`finish_saves`), then with hot exit saves the shown workspace and asks
  *Save / Don't Save / Cancel* only about tabs whose session could not be written (shown
  or parked); without hot exit (`session.hot_exit` off, a `--new-instance` editor) it asks
  about every modified tab, parked ones included, and *Don't Save* drops the text from the
  session too (`capture(frame, discard)`, `SessionStore.forget_buffers`).
- Every torn-down tab (closed, dropped, freed with its parked workspace) goes through
  `MainFrame._teardown_view`: `BufferClosed` for plugins, unwatch, LSP / git / debug detach.
  A parked workspace collects the settings keys changed meanwhile (`stale_keys`) and is
  configured once when shown again (`MainFrame._catch_up`; like any settings change, only
  the tabs on screen right away, the others when they are shown).

## Restoring: lazy tabs

Building an `EditorPage` (Scintilla + splitter + styles) costs 50-80 ms on the GUI thread
(more for big files); restoring 15 tabs eagerly took 1.3-1.9 s on a WSL project and painted
the window in pieces (measured on a big project). So `restore()`:

1. adds one **`TabPlaceholder`** per saved tab in a single `Freeze()/Thaw()` batch with
   `frame._bulk` set (no page-changed handling per tab) — a plain `wx.Panel` holding the
   `ViewState` (path, carets, scroll, folds), the tab title and tooltip; **no stat, no read**
   (duplicates by `path_key`, empty untitled tabs are skipped unless a plugin keeps state
   for them);
2. selects the saved active tab and calls `lazy.after_restore()`: the active placeholder is
   **materialised** (file read in the executor via `frame.read_file_async`, which also does
   the `is_dir` check off the GUI thread), then hot-exit placeholders are realised one per
   dispatcher turn, then `check_missing()` stats every other placeholder in the executor and
   drops those whose file is gone (an unreachable location — `p.anchor` missing — keeps the
   tab).

**Materialisation** (`LazyTabs.materialise`): a placeholder shown in any tab group
(`frame._on_page_changed` → `lazy.page_changed()`; after a restore the shown tab of every
group), `frame.open_file(path)` of its path (`lazy.open`, the caller's `then` runs after the
saved view state is applied), resuming a parked workspace whose active tab is one.
`frame._finish_open(..., place=...)` builds the page; `LazyTabs._swap` inserts it at the
placeholder's index — `EditorTabs.InsertPage` puts it into the placeholder's group — keeps
it shown there if the placeholder was, and removes the placeholder. A failed read drops the placeholder (missing / binary / now a folder) or keeps it with
an error (anything else, e.g. an unreachable share — retried on the next activation).

**Hot-exit buffers** keep their text (and undo history) in the placeholder and get a fresh
`Buffer` up front: its `session_id` names the buffer in the next capture (the saved file
was loaded, so the store deletes it once the new one is written). Everything that asks about
unsaved changes realises them first, synchronously (`lazy.realize_dirty()` /
`realize_if_dirty(page)`: `close_all`, `save_all`, closing the window without hot exit, the
tab's × button, `tab_ops.close_pages`).

**Who sees placeholders:** `frame.pages()` / `views()` / `all_views()` list materialised tabs
only (LSP, git, debug, forge, settings, disk events, minimap, outline never see a
placeholder — it is never watched, never dirty). Code that needs *every* tab asks
`frame.lazy`: `capture()` (a placeholder writes its `ViewState` + text back unchanged — a tab
is never lost), Goto Anything's open files (`lazy.paths()`), file tree rename / delete
(`lazy.remap`, `lazy.drop_under`, shown and parked notebooks), tab closing (`lazy.close`:
remembered for *Reopen Closed Tab*), `__main__.ensure_a_tab` (counts the pages of every
editor area: tabs restored only in floating windows mean no untitled tab is added).
Parking keeps placeholders in the parked notebook; a read finishing for a parked
placeholder is ignored (it loads when shown).

**Every editor area:** floating windows restore their tabs as placeholders too
(`lazy.add(..., notebook=area.notebook)`). `lazy.placeholders()` (no argument) lists those of
every shown area, `lazy.notebook_of(ph)` is the shown area's tabs holding one (None: closed
or parked) and the page is built there (`_finish_open(..., into=nb)`,
`add_restored_view(..., into=nb)`). `page_changed()` loads the shown tab of every group of
every area; only the active area's current tab takes the keyboard focus. `lazy.open` of a
placeholder in a floating window makes that window the active area (and raises it) when
asked to focus. See [floating-windows](floating-windows.md#session-wiring-f5).

Tests: `tests/ui/test_lazy_tabs.py` (incl. a guard that `workspace.load` + `restore` make no
`Path.exists/is_dir/is_file/stat` call on the project from the GUI thread).

**A tab's preview** (Markdown, plugins' preview providers — [markdown-preview](markdown-preview.md))
is saved per tab as `ViewState.preview` — also for untitled tabs, and written back
unchanged by a placeholder. Shared format (`core/previews.py`, vectors
`tests/vectors/previews/state.json`):

```json
"preview": {"provider": "markdown", "layout": "split", "shown": "edit",
            "sash": 0.42, "collapsed": false, "state": {"…": "the page's u3k.setState"}}
```

`provider`: the key the state belongs to (`markdown`, `<plugin>.<provider id>`; kept while
that plugin is not running — the tab then shows the editor or another provider with its
defaults); `layout`: `tabs` | `split` | `null` (the provider's default, Markdown:
`markdown.preview.layout`); `shown`: `edit` | `preview` (tabs layout); `sash`: the editor's
share of a split (0.05..0.95) or `null`; `collapsed`: an `always` preview is collapsed;
`state` (optional): the plugin page's state (≤ 512 KB). The key is left out when nothing was
chosen; each field is validated on its own (a bad one takes its default), so an old or
damaged session never fails.

**A preview-only tab** (Plugin API 1.3.0, a plugin's `preview_provider(preview_only=…)`)
carries `"preview_only": "<plugin>.<provider id>"` — written only for such tabs (older
editors ignore it and open the file as text). Its placeholder is realised with a stat of
the file, never a read (`LazyTabs.materialise` → `read_file_async(text=False)`), whether or
not the provider is registered yet; an invalid key is dropped (the tab opens as text).

**Tab groups** (a split editor area) are saved too: one `GroupState` per group, the active
group, `layout` (root orientation + ratios) and the whole split tree in
`misc["tab_layout"]` — see [editor-tabs](editor-tabs.md#session). Floating windows are
`misc["windows"]` — see [floating-windows](floating-windows.md).

## Plugins' state per tab

Plugins keep a JSON object per tab with `View.set_state` (Plugin API 1.2.0, e.g. the
connection of a SQL console). It lives on the tab's `Buffer.plugin_state` (plugin name →
object; `core/view_state.py`: JSON objects only, at most 512 KB per plugin and tab, `{}`
removes the entry) and is saved per tab as **`"plugin_state"`** in `session.json`:

```json
{"path": null, "untitled_id": "3", "display_name": "SQL console", "dirty": false,
 "buffer_id": "b12", "plugin_state": {"sql_client": {"connection": "dev"}}}
```

* The field is written only when some plugin keeps something, so sessions without plugin
  state are byte-for-byte what they were (format version 1; older editors ignore it).
  Reading is tolerant: entries whose key is not a plugin name or whose value is not a valid
  state are dropped.
* **Untitled tabs:** an *empty* untitled tab is normally not saved; with plugin state it is,
  as a hot-exit buffer with an empty text and `"dirty": false` — restored as a clean tab
  (`add_restored_view` sets the save point; its placeholder is not `dirty`, so nothing asks
  before closing it). A non-empty untitled tab is saved as before.
* **Restore:** a hot-exit tab gets the state with its pre-made `Buffer`
  (`restored_buffer`), a lazily restored file tab in `LazyTabs._swap` — before
  `BufferOpened`, so a plugin's `file_opened` handler finds it. A placeholder that is never
  shown writes its state back unchanged.
* **Uninstall:** `PluginHost.forget_view_state` removes the plugin's entry from every open
  tab (built, placeholder, parked project); sessions on disk lose it when restored
  (`restore()` keeps only plugins the host knows: `PluginHost.knows_plugin`). Disabling a
  plugin keeps its state.

## Undo journal

Scintilla 5.0 can't export or import its undo stack, so every `EditorView` keeps an
`UndoJournal` that mirrors it from `EVT_STC_MODIFIED` (spike
`spikes/s08_undo_notifications.py`):

- **User changes** → `journal.record(op, start=...)`. `STC_STARTACTION` on the notification
  means Scintilla opened a new undo step; this already covers typing coalescing,
  `BeginUndoAction`/`EndUndoAction` groups (`view.undo_group()`) and the save point. Ops of a
  step are merged (typing a word = one insert op).
- **Undo/Redo** (from any source — our commands, Scintilla keys, the context menu) →
  `journal.performed(...)`. At the notification flagged `STC_LASTSTEPINUNDOREDO` the journal
  moves one step and checks that Scintilla did exactly what the journal recorded.
- **Anything unexpected** (mismatch, undo past the oldest kept step, a step bigger than the
  limit) *rebases* the journal: it drops its steps and starts over from the current text,
  asking the view whether that text is at the save point. The persisted history can only get
  shorter, never wrong. `journal.rebases` counts this; tests assert it stays 0.
- `EmptyUndoBuffer()` (file load, reload) resets the journal; `SetSavePoint()` (save) moves
  its `save_at`; `mark_restored_dirty()` clears it (no state equals the file).
- Size: `session.undo_history_mb` (default 4 MB of edited text per buffer, oldest steps
  dropped first; 0 = off). `view.load()` pauses the journal so a big file's text isn't
  copied into a Python string.

### Saving and restoring

`view.history_snapshot()` gives an immutable `JournalSnapshot` (O(steps) copy, safe to hand
to the executor). The store keeps only what restores quickly (`JournalSnapshot.limited`,
budget ≈ ops × text size ≤ 2e9 bytes moved, redo steps dropped first) and writes a hash of
the `.txt` into the `.undo` file, so a torn pair after a crash is ignored.

On restore, `view.restore_text(text, history)`:

1. `history.base_text(text)` inverts the done steps from the saved current text (every
   inverted insert must find its text; redo steps must apply on top) → the base text.
2. Base text, `EmptyUndoBuffer`, then every step replayed as one undo group; the save point is
   set after step `save_at`. If `save_at` is `None` the save point is made unreachable the way
   Scintilla does it itself (save after step 1, undo, redo the step anew).
3. `Undo()` for every redo step, then an end-to-end check (`GetText() == text`).

Any failure falls back to the old behaviour: text without history, dirty until saved.

Tests: `tests/core/test_undo_journal.py` (a fake document drives the journal through random
edit/undo/redo sessions and restores them), `tests/ui/test_smoke.py` (the same against real
Scintilla, plus a full hot exit round-trip).

## Pane layout

AUI perspective strings (docking, sizes, tab stacks, visibility, floating windows'
`floatx/floaty/floatw/floath`). Two levels (ARCHITECTURE §11):

- **Project** → `session.misc["pane_layout"]` (captured with every session save; in
  `<project>/.untitled/local/session.json` since 0.7.1, see above).
- **No project** → the global default `AppPaths.default_layout`
  (`<data>/layout/default.perspective`), which also seeds projects without a layout of their
  own (`PaneManager.load(None)` → `global_default` → built-in `remember_default`).
- `ui/layout_keeper.py` compares `SavePerspective()` once a second and saves a change after
  it has been stable for one tick (AUI has no "layout changed" event): project → session
  `save_async`, no project → the default file. Also saved when leaving the no-project
  window and on close.
- `PaneManager.load` runs `keep_floating_on_screen()`: a floating pane whose title bar is on
  no connected monitor (`wx.Display`) moves onto the primary display
  (`core/screen.fit_on_screen`, pure + tested). Windows clamps coordinates to ±32768.

