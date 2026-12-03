# Local history (the store)

Snapshots of files kept in the user data folder, so a later UI can show a file's timeline,
diff an old version against the current text, restore it and recover deleted files, and a
later "agent changes review" can take a checkpoint before an agent edits files. This page
describes the **store** (`services/local_history/`, pure policy in `core/history_policy.py`);
nothing in the editor calls it yet — the save / reload / revert hooks and the UI come later.
Both packages are wx-free.

## On disk

```
<data dir>/history/                 # <U3K_HOME>/data/history in tests
    <project-id>/                   # one store per project; 16 hex digits
        index.db                    # SQLite, WAL mode (+ index.db-wal / -shm while open)
        blobs/<aa>/<sha256>         # zlib-compressed bytes, <aa> = first two hex digits
    _noproject/                     # files outside every open project root
```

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

`Entry`: `id, path, time_ms, reason, size, blob, lines, checkpoint_id, encoding_info, stored`.

* `snapshot` returns `None` when it stored nothing: history disabled, path excluded, file
  bigger than `history.max_file_kb`, binary, **the same bytes as the file's newest snapshot**,
  or a failure (logged). With a `checkpoint_id` the identical-content skip is off: the agent
  review needs its row even when the file did not change. Skips are logged at DEBUG.
* **No call raises.** A corrupt / unreadable store, a full disk (one WARNING per store and
  process, then quiet), a locked database after the busy timeout: the call logs and returns
  `None` / `[]` / an empty result. A save must never fail because of history.
* **Corrupt database**: detected at the first use (`quick_check`) or when a call hits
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
| `history.max_total_mb` | `500` | compressed bytes of the distinct blobs of a store (per project) |
| `history.max_file_kb` | `2048` | bigger files are skipped |
| `history.exclude` | `.git/`, `node_modules/`, `.venv/`, … | `.gitignore` patterns (the project's `core.ignore.compile_lines`), relative to the project root; outside a project matched against the path without its drive |

Binary files (a NUL byte in the first 8 KB, except UTF-16 / UTF-32 text) are always skipped.

**Pruning** (`core.history_policy.prune_plan`, pure): rows older than `max_days`, then the
oldest rows until the bytes still referenced fit `max_total_mb` (a blob shared by several
rows frees its bytes only with its last reference). **The newest version of every file is
never pruned.** It runs on the writer thread, once after a store is first used in a process and
after every 50 snapshots of a store, and on `prune()`.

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
* Agent review: take `snapshot(path, bytes_before, "agent", checkpoint_id=cp)` for every file
  an action is about to change, then `entries_for_checkpoint(cp)` lists the "before" versions;
  `latest(path, before=...)` finds the version a given time / snapshot replaced.

## The editor side (recorder, hooks, diff source)

* `Application.history_recorder` (lazy; `LocalHistory.from_settings` with the open project
  roots — shown and parked — shut down after the runtime) is a
  `services/local_history/recorder.py:HistoryRecorder`. `record(path, data, reason, *,
  checkpoint_id=None, encoding_info=None)` is the generic fire-and-forget call (agent
  review uses it); it never raises and returns at once, work runs on the runtime / the
  store's writer thread. Pure decisions and row texts: `core/history_ui.py`.
* Hook points: `ui/documents.py:_write_view` — the async write runs
  `_write_recorded` in its worker thread: `prior_disk` (blocking: only when the store has
  nothing of the file; one stat + one lookup + one read, bounded by `max_file_kb`), the
  write, then `record_saved` (bytes, or text encoded with the buffer's format). A sync
  save (closing) skips the prior read. `reload_view.done` → `_record_reload`: the dirty
  buffer text (`reload`), then the disk content read again (`reload`).
  `ui/git/bridge.py:discard` / `apply_selection` and `WorkingChanges` / `Untracked`
  discard (`GitSource.before_discard`, set by `DiffTab`) → `snapshot_before_revert`
  (`revert`). Branch switches are not hooked.
* Diff source: `ui/diffview/history.py:HistoryVersion` (kind `history`, computed document,
  no caps). The UI keeps `buffer_text` current through `buffer_provider` /
  `sync_buffer()` (GUI thread) — `DiffTab.file_saved` and `ui/history/actions.open_diff`
  call it before a refresh; unsaved edits show up on the next save or re-open. Context key
  `history_diff` = `diffview.is_history(frame)`.
* **Hunk restore is not built.** It needs (a) `DiffController.stage` to hand the source
  the document's hunk row ranges (today `apply` gets git hunk indexes + an `FileDiff`),
  and (b) `apply` running on the GUI thread (it runs on the runtime; the buffer is a
  widget) — i.e. a host op for "apply text to buffer" next to `run(write=True)`.
* UI: `ui/history/actions.py` (panel, diff, restore, deleted), commands in
  `ui/commands/history_cmds.py`.
