# Local history (the store)

Snapshots of files kept in the project (`.untitled/local/history/`) or in the user data folder, so a later UI can show a file's timeline,
diff an old version against the current text, restore it and recover deleted files, and a
later "agent changes review" can take a checkpoint before an agent edits files. This page
describes the **store** (`services/local_history/`, pure policy in `core/history_policy.py`)
and, at the end, the editor's hooks and UI that use it. Both packages are wx-free.

## On disk

```
<data dir>/history/                 # <U3K_HOME>/data/history in tests
    <project-id>/                   # one store per project; 16 hex digits
        index.db                    # SQLite, WAL mode (+ index.db-wal / -shm while open)
        blobs/<aa>/<sha256>         # zlib-compressed bytes, <aa> = first two hex digits
    _noproject/                     # files outside every open project root

<project>/.untitled/local/history/  # the same layout (index.db + blobs/) inside an eligible project
```

**Which place** (`LocalHistory`, `LocalState.history_dir`): the same rules as the session
(`docs/dev/sessions.md`). A file belongs to the deepest open project root containing it. Its
versions are *written* to `<project>/.untitled/local/history/` when the project is eligible
(`project_state.eligible`: a local, not-broad folder), no write into it failed in this
process and `.untitled` / `.untitled/local` / `.../history` / `index.db` (and its
`-wal` / `-shm` / `-journal` files) are no link or junction; otherwise to the data folder (files outside a project, the no-project window,
network shares, drive roots, the home folder, read-only folders). Before a write
`LocalState.ensure(root, "history", "blobs")` creates the folders and the self-ignoring
`.gitignore`; a snapshot the policy skips (excluded, binary, too big) creates nothing. If the
project store cannot be written (`OSError` from `ensure`, or the store's `write_error` after
a failed `snapshot`: unwritable folder, newer schema, oversized
index) `LocalState.failed(root)` logs once and *that* snapshot and every later one of the
project go to the data folder. **Network roots** (`paths.is_unc_path` on the root string:
`\\server\share`, `\\wsl.localhost\...`, `\\wsl$\...`, `\\?\UNC\...`; pure, no file system
access) never get a project store: `LocalState.history_dir` returns None for reading and
writing, so nothing is opened, created or waited for (SQLite cannot lock files on SMB / 9P
shares: every call ended in `database is locked` after the 5 s busy timeout, leaving a
0-byte `index.db`); an `index.db` already there is never opened or deleted. This is the
history only: the agent-changes checkpoints (JSON files, `store_dir`) still live in WSL
projects. A **read** that fails with an SQLite `OperationalError` (not a corrupt index,
which has its own flow) reaches `LocalState.failed(root, error, reading=True)` through
`ProjectStore(on_read_error=...)`, and `history_dir` returns None for a root that failed in
this run, reading included: a mapped network drive costs one timeout per run, not one per
list. **The on-disk format is the same in both places** (no
migration, no format change): the project store only has another folder and another store id
(`<project-id>-p`, so ids of the two places never clash: `LOCAL_SUFFIX`).

**Reading** (`timeline`, `latest`, `deleted_files`, `entries_for_checkpoint`) asks every place
that has an index for the file's project (the project's first, the data folder's when it
has an `index.db`) and merges: `history_policy.merge_newest_first` sorts by time, newest
first, and drops an entry of a later place with the same `(time_ms, blob)` as one of an
earlier place (the same version recorded twice). The project's place is read even after a
write failure that left the store working (e.g. a full disk: versions recorded before stay
visible) but not after a failure that made it unreadable (`database is locked`, see above),
a network root, a link / junction or a project that is not eligible; reading never creates a folder. A snapshot id of the project
place resolves through the open project roots (`<project-id>-p:<row>`), so an id of a project
that is not open is unknown (`None`). `prune()` / `stats()` cover every data-folder store and
the project stores of the open projects.

**Retention applies per place**: `max_days` is global anyway; `max_total_mb` is the budget of
one `index.db` + `blobs/`, so a project with versions in both places may use up to twice the
budget (the newest version of every file is kept in both). Simple, predictable, and each
store prunes itself without looking into the other.

## Foreign stores (history inside a project folder)

`.untitled/local/` is gitignored, but a folder can still arrive with someone else's history
(an archive, a copied folder, a synced directory). The project store is therefore
**untrusted data**, opened with `ProjectStore(..., untrusted=True)`:

* **Nothing is executed or applied.** A version is only ever shown in a diff tab or restored
  by the explicit command *Restore This Version* / *Restore Deleted File…* (which replaces a
  buffer's text in one undo step; nothing is saved until the user saves). No hook, startup
  step or index content writes a file, opens a tab or runs anything. That is why — unlike
  sessions (`StateSigner`) — history needs **no signature**: the worst a forged history does
  is to show text the user then has to choose to restore. Do not add an auto-apply path
  without adding one.
* **Paths never leave the project.** A row's `path` is used to check existence
  (`deleted_files`) and as the target of *Restore Deleted File*; `safe_entry_path` accepts it
  only when it is a string inside the project root (no `..`, NUL, UNC / `\?\` / device
  spelling, no other drive, no Windows device names; reuses `project_state.safe_tab_path`).
  A project inside WSL (`\\wsl.localhost\<distro>\...`, Windows only) is compared by
  distribution + Linux path instead: the row must use exactly the canonical spelling the
  store writes (`project_state.safe_wsl_path`, shared with session tabs; `\\wsl$\`, `\\?\UNC\...`, `//...` and every other UNC /
  device form are refused), be in the root's distribution below its Linux path, and every
  part must be a name Windows can open (`safe_parts`). Other rows are left out of every
  listing.
* **Blob names are hashes.** `blob` must match `[0-9a-f]{64}` (`is_blob_name`) before it names
  a file (read, delete, orphan sweep); a row that fails is skipped when reading and deleted by
  `prune`. Column types are checked (SQLite does not enforce them): a row with a text
  `time_ms`, a `None` size and so on is skipped, not raised on. `time_ms` must lie between
  the epoch and 3000-01-01 (`valid_time`, `MAX_TIME_MS`); the listing queries filter such
  junk in SQL too (`_TIME_OK`), so a junk row that sorts first cannot hide a file's real
  newest version, and `prune` deletes it. The UI's time formatting never raises (`?`).
* **Exactly our schema.** Before anything is written to it (no WAL switch, no migration),
  `ProjectStore._check_schema` compares the file's `sqlite_schema` (type, name, table and
  SQL text of every object, read with `LIMIT 64`) with what this editor's migrations create
  for its `user_version` (`store.expected_schema`, built on an in-memory database). Any
  difference — a view (a `snapshot` view over an endless recursive CTE hangs a plain
  `SELECT`), a trigger (an `INSTEAD OF INSERT` trigger makes inserts vanish), a virtual
  table, an extra column / table / index, an expression index, `sqlite_stat1`, an unknown
  or newer `user_version` — makes the store unavailable for the process: one warning, the
  service writes the project's versions to the data folder (`LocalState.failed`), and the
  foreign file is never changed, moved or "repaired". The data-folder stores are the
  user's own and are not checked like that.
* **Every statement has a deadline.** An untrusted store's connections are
  `_BoundedConnection`s: each `execute` gets `STATEMENT_BUDGET_S` (5 s) plus the 5 s busy
  timeout (waiting for another process's lock is no hang) for running and fetching,
  enforced by SQLite's progress handler; a statement past it fails with `SQLITE_INTERRUPT`
  and the store is unavailable for the rest of the process. So the single history writer
  thread can never be held for good by one store.
* **Bounded.** An `index.db` over 512 MiB (`MAX_INDEX_BYTES`) is not opened (the store is
  unavailable, the service falls back to the data folder); listings return at most 100 000
  rows (`MAX_ROWS`), a prune reads at most the newest 200 000 (`PRUNE_MAX_ROWS`, see
  Pruning); a blob inflates to at most its recorded size and never above 256 MiB (a zlib
  bomb is refused), its compressed file is read only up to `size + size/100 + 1 KiB`, and
  its SHA-256 must match; strings are capped.
* **Version size.** In an untrusted store a row whose recorded `size` is over
  `history_policy.foreign_read_limit(history.max_file_bytes)` =
  `max(history.max_file_kb, 2048) KiB` (read at every call; never above 256 MiB) is left
  out of every listing and `entry` / `read` answer `None` — what this editor could have
  written there, so a forged row cannot make Compare / Restore inflate, decode and diff
  hundreds of MB. The floor of 2048 KiB (the default) keeps versions visible when the
  user lowers the setting later.
* **`encoding_info`** is reduced to `encoding` (a *text* codec: `rot13`, `hex`, `base64` ...
  are refused), `bom` (bool) and `eol` (one of the three line endings).
* **SQLite itself**: `PRAGMA trusted_schema=OFF` and `SQLITE_DBCONFIG_DEFENSIVE` on every
  connection; any `sqlite3` / `OSError` is logged and answered with an empty result, never
  raised into the UI.
* **A corrupt / not-a-database project index is never moved aside on its own** (the data
  folder's store still is, see Corrupt database). `ProjectStore` with `untrusted=True`
  checks the 16-byte header before it opens SQLite at all (SQLite deletes the `-wal` /
  `-shm` of a file it takes for no database) and treats `SQLITE_CORRUPT` / `NOTADB` as
  `store.corrupt`: the store is unavailable, `on_corrupt(exc)` fires once. The service
  (`LocalHistory(on_corrupt=(root, index_path))`) feeds `core/history_corrupt.py:
  CorruptStores`, a thread-safe state machine per store id: found (`PENDING`) → asked
  (`ASKED`) → `REPLACE` / `KEEP`; `found()` is true once per project and session, so the
  question is asked once. While the state is not `REPLACE`, `_local_store` answers `None` for
  reading and writing (nothing in the folder is opened or written) and versions go to the
  data folder — without `LocalState.failed`, which would also move the session. The GUI
  (`Application._history_corrupt_found` → `Dispatcher.post` → `dialogs.ask_replace_history`)
  calls `corrupt_asked(root)` and then `resolve_corrupt(root, replace=...)` through the
  runtime. Replace runs `ProjectStore.replace_corrupt()` on the history writer thread (same
  move as `_quarantine`; a failed move = `KEEP`). Nothing is persisted: the next session
  asks again. The callback only posts, the dialog never runs on the writer or the runtime
  thread, so a save never waits for the answer. A file that is a real SQLite database but
  damaged inside is opened by SQLite (it may touch the `-wal` as usual) before it is found
  corrupt.
* **Links** (`platform.is_redirected`, an `lstat`: a link is never followed to find out):
  `blobs/`, `blobs/<aa>` and the blob file are checked before a blob is written, read
  (`read` answers `None`: a link to `\\host\share` would connect with the user's
  credentials) or deleted; the orphan sweep does nothing when `blobs/` itself is a link (it
  could be another store's) and skips `<aa>` folders and files that are links;
  `.untitled`, `local`, `history`, `index.db` and the files SQLite opens and writes next
  to it (`index.db-wal`, `-shm`, `-journal`: `project_state.HISTORY_DB_FILES`) are checked
  before the store is used at all, for reading too (`LocalState.history_dir`).

Residual risks: a forged index can show *wrong* text for a file (a diff the user judges) and
can make the project store unusable (the data folder takes over); `index.db-wal` / `-shm`
files (not links) in a folder are opened by SQLite with the database (a crafted WAL is a SQLite-level risk
the defensive mode mitigates, not removes).

* **project-id** = first 16 hex digits of the SHA-256 of `core.paths.path_key(root)`:
  normalised, case-folded on Windows, every WSL / UNC spelling of a folder gives one id.
  The root's display spelling is kept in the `info` table.
* **Blobs** are content-addressed by the SHA-256 of the *uncompressed* bytes, written with
  `core.safe_write.atomic_write` (temp file + fsync + replace). Identical content is stored
  once per project, however many snapshots / files share it. `read` verifies the hash.
* The store never decodes text: bytes stay bytes (encoding, BOM, line endings are the
  editor's business). `encoding_info` (any JSON-able mapping, e.g.
  `{"encoding": "utf-8", "bom": false, "eol": "\r\n"}`) is stored as JSON for the UI to
  reopen the text correctly; the only key the store looks at is `encoding` (a UTF-16 / 32
  name switches off the NUL-byte binary sniff).

### Schema (`PRAGMA user_version` = 1)

`snapshot(id INTEGER PK AUTOINCREMENT, key, path, time_ms, reason, blob, size, stored,
lines, checkpoint_id, meta)`:

| column | meaning |
|---|---|
| `key` | `path_key` of the file (case-folded on Windows): one timeline per key |
| `path` | the normalised path as spelled by the caller (shown in the UI) |
| `time_ms` | UTC, ms since the epoch |
| `reason` | `save` \| `reload` \| `agent` \| `revert` \| `manual` — an open string |
| `blob`, `size`, `stored` | SHA-256 hex, bytes, bytes on disk (compressed) |
| `lines` | line count (`NULL` = unknown) |
| `checkpoint_id` | text; set by the agent review for the snapshots of one checkpoint |
| `meta` | JSON (`encoding_info`) |

plus `info(key, value)`. Indexes: `(key, time_ms DESC, id DESC)`, `checkpoint_id` (partial),
`blob`, `time_ms`. **Migrations**: `store.MIGRATIONS[n]` upgrades `user_version == n` to
`n + 1` inside one `BEGIN IMMEDIATE` (so two processes never both migrate); append, never edit
a released step. A database with a *newer* `user_version` (a newer editor wrote it) is left
untouched and the store is unusable in this process (calls return `None` / empty, one warning).

**Journal mode: WAL** (+ `synchronous=NORMAL`, `busy_timeout` 5 s). A second editor
process (`--new-instance`) may open the same store: in WAL readers never block the writer
and vice versa, writers wait for each other up to the busy timeout. The mode is persistent
in the file; only the first connection sets it (with a retry — SQLite's busy handler does not
always wait for the mode switch). The data folder is local; WAL does not work on network
shares.

## API

`LocalHistory` (`services/local_history/service.py`; a `snapshot` result is a `SnapshotId`,
an opaque `"<project-id>:<row id>"` string):

```python
h = LocalHistory.from_settings(settings, roots=lambda: open_project_roots)   # or LocalHistory(limits=..., roots=...)
await h.snapshot(path, data: bytes, reason, *, checkpoint_id=None, encoding_info=None) -> SnapshotId | None
await h.timeline(path) -> list[Entry]                       # newest first
await h.read(snapshot_id) -> bytes | None
await h.entry(snapshot_id) -> Entry | None
await h.latest(path, *, before: int | SnapshotId | None = None) -> Entry | None   # int = time_ms, strictly before
await h.entries_for_checkpoint(checkpoint_id, *, project_root=None) -> list[Entry]  # oldest first; all stores without a root
await h.deleted_files(project_root | None) -> list[DeletedFile]   # path + its newest Entry
await h.prune() -> PruneResult
await h.stats() -> StoreStats                               # snapshots, files, blobs, stored_bytes, logical_bytes, stores
h.shutdown()
```

`snapshot` returns the id of the store it wrote to (the project's or the data folder's); `timeline_sync` /
`latest_sync` are the blocking, merged twins for worker threads. `store_for(path)` is the store
new versions of the file go to now.

`Entry`: `id, path, time_ms, reason, size, blob, lines, checkpoint_id, encoding_info, stored`.

* `snapshot` returns `None` when it stored nothing: history disabled, path excluded, file
  bigger than `history.max_file_kb`, binary, **the same bytes as the file's newest snapshot**,
  or a failure (logged). With a `checkpoint_id` the identical-content skip is off: the agent
  review needs its row even when the file did not change. Skips are logged at DEBUG.
* **No call raises.** A corrupt / unreadable store, a full disk (one WARNING per store and
  process, then quiet), a locked database after the busy timeout: the call logs and returns
  `None` / `[]` / an empty result. A save must never fail because of history.
* **Corrupt database** (data-folder store; a project store asks first, see Foreign stores): detected at the first use (`quick_check`) or when a call hits
  `SQLITE_CORRUPT` / `NOTADB`; the file (and its WAL files) is moved to
  `index.db.corrupt-<timestamp>` and a fresh one starts (the old blobs become orphans and are
  pruned later). If the file cannot be moved (another process has it open) the store is
  unusable for the process, quietly.
* **Routing**: a file belongs to the deepest of `roots()` that contains it, else
  `_noproject`. A file edited under two different project windows keeps two timelines.
  **Renames are not tracked**: history is per path; after a rename the file starts a new
  timeline and the old name shows up in `deleted_files`.
* `deleted_files` checks existence with `os.path.exists` once per file (newest first), at
  most 5000 files and 5 s per call, off the loop; the result is what was decided in time.
* Blocking twin: `h.store_for(path)` returns the `ProjectStore` (same methods, synchronous,
  `limits` passed explicitly) for code that already runs on a worker thread and for tests.

### Threading

Every coroutine runs the blocking store call off the event loop: `snapshot` / `prune` on one
dedicated writer thread (`DaemonThreadPool(1)`: FIFO, so two saves of a file are stored in
order; a long prune delays later snapshots but never the GUI), reads on the loop's default
executor. **SQLite connections are opened per call** and closed again (sub-millisecond), so
a connection never crosses threads and there is no connection state to share with a second
process. `LocalHistory` must be used from a running event loop (`AsyncRuntime`'s); GUI
callers use `run_async(...)` + `Dispatcher` as everywhere ([threading](threading.md)).

## Limits (settings `history.*`, read at every call)

| key | default | |
|---|---|---|
| `history.enabled` | `true` | `false`: nothing new is kept, reading still works |
| `history.max_days` | `30` | older versions are pruned; `0` = no age limit |
| `history.max_total_mb` | `500` | compressed bytes of the distinct blobs of a store (per project **and place**: the project's folder and the data folder each have one) |
| `history.max_file_kb` | `2048` | bigger files are skipped |
| `history.exclude` | `.git/`, `node_modules/`, `.venv/`, … | `.gitignore` patterns (the project's `core.ignore.compile_lines`), relative to the project root; outside a project matched against the path without its drive |

Binary files (a NUL byte in the first 8 KB, except UTF-16 / UTF-32 text) are always skipped.

**Pruning** (`core.history_policy.prune_plan`, pure): rows older than `max_days`, then the
oldest rows until the bytes still referenced fit `max_total_mb` (a blob shared by several
rows frees its bytes only with its last reference). **The newest version of every file is
never pruned.** It runs on the writer thread, once after a store is first used in a process and
after every 50 snapshots of a store, and on `prune()`. One prune reads at most the newest
`PRUNE_MAX_ROWS` (200 000) rows — a file with a row among them has its newest row among them
too, so the protection holds; in a bigger store the older rows get only the age rule, in SQL
(`_prune_tail`: past `max_days` and not the newest of their file, at most 200 000 per prune),
and the size budget looks at the rows read. A blob is deleted when no row references it any
more (one indexed lookup per candidate); the orphan sweep runs only when the store has at
most 200 000 distinct blobs.

Crash safety: a snapshot writes the **blob first, then the row**; a prune deletes the **rows
first** (one transaction), then the blobs nothing references (a second transaction, so a
concurrent snapshot either has its row in or re-checks that its shared blob still exists
after inserting the row). A crash can therefore only leave *orphan blobs* (and stale
`.u3k-tmp` files), never a row without its blob; a prune removes orphans older than one hour
(the grace keeps the blob of a snapshot that is in flight in another process).

## For the UI and agent-review clients

* Timeline: `timeline(path)`; show `reason`, `time_ms`, `size`, `lines`. Diff: `read(id)` +
  the current text decoded with `encoding_info`. Restore: take a snapshot with reason
  `revert` of the *current* text first, then write the old bytes.
* Deleted files: `deleted_files(root)`, then `read(entry.id)`; reopen via `entry.encoding_info`.
* Hooks to call (later): after a successful save (`save`), before an outside-change reload
  (`reload`), before reverting / agent edits (`revert`, `agent`).
* Agent review ([agent-changes](agent-changes.md)): takes `snapshot(path, bytes_before,
  "agent", checkpoint_id=cp)` for the files of a checkpoint; `entries_for_checkpoint(cp)`
  lists those "before" versions; `latest(path, before=...)` finds the version a given time /
  snapshot replaced.

## The editor side (recorder, hooks, diff source)

* `Application.history_recorder` (lazy; `LocalHistory.from_settings` with the open project
  roots — shown and parked — shut down after the runtime) is a
  `services/local_history/recorder.py:HistoryRecorder`. `record(path, data, reason, *,
  checkpoint_id=None, encoding_info=None)` is the generic fire-and-forget call (agent
  review uses it); it never raises and returns at once, work runs on the runtime / the
  store's writer thread. Pure decisions and row texts: `core/history_ui.py`. At exit
  `Application.shutdown` calls `recorder.drain(HISTORY_DRAIN_S = 2 s)` before the runtime
  cancels its tasks, so the versions of the saves made while closing are kept (a slow
  store holds the exit at most that long).
* **Invariant: a save, a git discard and a reload never wait on the history store** — not
  on opening it (`quick_check`, a migration's `BEGIN IMMEDIATE`), not on a query, not on a
  lock. Where the content *before* the operation is needed, the editor reads the file
  itself (bounded by `max_file_kb`) and hands the bytes to the recorder; the store decides
  later, on its writer thread, whether they are new (a snapshot with the same bytes as the
  file's newest version is skipped). Tested with a store whose every call blocks and with
  hostile `index.db` files (`tests/services/local_history/test_history_hostile_store.py`).
* Hook points: `ui/documents.py:_write_view` — the async write runs
  `_write_recorded` in its worker thread: `prior_disk` (one stat + one read, bounded by
  `max_file_kb`; no store access), the write, then `record_saved` (fire and forget: the
  replaced content, then the saved bytes or text encoded with the buffer's format). A sync
  save (closing) skips the prior read. `reload_view.done` → `_record_reload`: the buffer
  text, dirty or clean (`reload`; skipped by the store when it is the newest version, so
  a clean buffer adds one only when the history lacked its text), then the disk content
  read again (`reload`). The buffer is copied on the GUI thread only when `GetLength()`
  is within `history_ui.buffer_copy_limit` (`max_file_kb`; 3× for non-UTF-8 encodings).
  `ui/git/bridge.py:discard` / `apply_selection` and `WorkingChanges` / `Untracked`
  discard (`GitSource.before_discard`, set by `DiffTab`) → `snapshot_before_revert`
  (`revert`): awaits only the file read, the snapshot itself is fired. Branch switches are
  not hooked.
* Diff source: `ui/diffview/history.py:HistoryVersion` (kind `history`, computed document,
  no caps). The UI keeps `buffer_text` current through `buffer_provider` /
  `sync_buffer()` (GUI thread) — `DiffTab.file_saved` and `ui/history/actions.open_diff`
  call it before a refresh; unsaved edits show up on the next save or re-open. Context key
  `history_diff` = `diffview.is_history(frame)`.
* **Hunk / line restore** is the generic *row operation* `restore` of the diff view (see
  `diffview.md`, "Row operations"): `caps.restore`, `HistoryVersion.apply_rows` builds a
  `BufferEdit` with `core/hunk_restore.restore_rows` (pure: CRLF-safe, no-EOL last lines,
  start / end of file, pure additions / deletions), the host applies it on the GUI thread
  (`ui/diffview/buffer_op.py`, one undo step, the file is opened first when needed, refused
  when the buffer differs from the diff's new text). Command `history.restore_hunk`
  (`ui/history/actions.restore_hunk`). Text fallback: the history source's `patch_text`
  is `hunk_restore.unified_text` of the same document, the text tab carries the source
  (`diffview.TEXT_SOURCE_ATTR`), and the caret's `@@` index is the document hunk index
  (header compared).
* UI: `ui/history/actions.py` (panel, diff, restore, deleted), commands in
  `ui/commands/history_cmds.py`.
