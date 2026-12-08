# Local history

The editor keeps older versions of your files, so you can see what changed and get text
back after a bad save, an outside change or a Git discard. It works without Git.

## What is kept, and when

* **On every save**: the saved text, and before it the content the save replaces when that
  is not already the newest version (the first save of a file, or a change made by another
  program the editor did not see), so the very first edit can be undone.
* **Before a reload after an outside change** (a `git checkout`, another program, an
  agent): the text of the tab — your unsaved edits, or the text as it was opened when the
  history did not have it yet — and then the new content on disk.
* **Before a Git discard** (file, hunk or lines, from the Changes pane, the diff tab or the
  commands): the file as it was on disk.

Not kept: binary files, files bigger than `history.max_file_kb`, files matching
`history.exclude` (`.git/`, `node_modules/`, `.venv/` …) and identical consecutive versions.
Renames are not tracked: after a rename the file starts a new history and the old name
shows up under *Restore Deleted File*. History is per project folder.

## Where it is stored, limits, privacy

Compressed copies of file contents are kept in one of two places:

* **In the project**, in `.untitled/local/history/`, for files of an open project whose
  folder can hold its own state (a local folder; not a network share, a drive root or your
  home folder; writable). The folder ignores itself, so Git never sees it, and the history
  moves with the project folder (rename, move or copy it, and the versions come along).
* **In the editor's data folder** (`history/` next to the other user data, one folder per
  project) for everything else: files outside a project, the window without a project,
  projects that cannot hold it, and a project whose folder turned out not to be writable
  (the log says so once; from then on that project's new versions go to the data folder).
  Projects opened through a network or WSL path (`\\server\share\...`,
  `\\wsl.localhost\<distro>\...`) always keep their versions here: the database the
  history uses cannot lock files on such shares, so every call would wait several seconds
  and then fail. A project folder on a mapped network drive (`Z:\`) that fails in the same
  way is read and written in the data folder for the rest of that run.

Showing the history, restoring a version and *Restore Deleted File* read **both** places
and merge them by time, so versions kept earlier or during such a fallback never disappear.
**The versions include everything you save, also secrets in files** — anyone who can read
the project folder (or your user data folder) can read them. Do not send a project folder
to someone without deleting `.untitled/local/history/` first if that matters. History that
arrives inside a folder you did not create (an archive, a copied folder) is treated as data
from a stranger: it is only shown in a diff and restored when you ask for it, and entries
that point outside the project are ignored; a history index that is not exactly what the
editor writes (or answers too slowly) is not used at all — the project's new versions go to
the data folder, and the file is left as it is. A history file in the project that is
**damaged** (not a database, corrupt) is not touched either: the editor asks once per
project and session whether to *Replace* it with a new, empty one (the damaged file is kept
next to it as `index.db.corrupt-<time>`) or *Keep and use my data folder* (closing the
dialog means keep). Until you answer, and after Keep, the versions go to the data folder and
nothing in the project's history folder is changed; the question comes back in the next
session. A damaged history in the data folder is replaced without asking. Saving,
reloading and discarding never wait for the history (or for your answer). Settings:

| setting | default | meaning |
|---|---|---|
| `history.enabled` | `true` | `false`: nothing new is kept (existing versions can still be shown) |
| `history.max_days` | `30` | older versions are deleted; `0` = no age limit |
| `history.max_total_mb` | `500` | disk budget **per place**: the project's `.untitled/local/history/` and the data folder's copy for that project are each kept within it |
| `history.max_file_kb` | `2048` | bigger files are skipped |
| `history.exclude` | build / cache folders | `.gitignore`-style patterns |

The newest version of every file is never deleted by the limits. To turn history off set
`"history": { "enabled": false }`; delete the `history` folder (and the project's `.untitled/local/history/`) to remove what exists.

## Commands

* **Local History: Show File History** (palette, File menu, tab menu, file tree menu):
  the versions of the file, newest first, with time, reason, size and line count.
  **Enter** opens the version in a diff tab (`DIFF: main.py (history 12:41)`): the version
  on the left, the file's current text on the right (it follows saves of the file).
  **Ctrl+Enter** restores the version.
* **Local History: Restore This Version** (palette or File menu while a history diff tab is
  active): replaces the text of the file's tab with the version — one undo step, nothing is
  written until you save. A file that is not open is opened first.
* **Local History: Restore Deleted File…**: the project's files that have history but are
  gone from disk, with when they were last seen. The newest version opens as an unsaved
  tab at the old path; Save writes it back. If the folder is gone too it opens as an
  untitled tab.

### Restoring one hunk or some lines

In a history diff every hunk bar has a **Restore hunk** button; select lines (click the line
numbers, Shift+click to extend) and **Restore lines** appears. Both put the old version's
text back into the file's tab: removed lines return, added lines disappear, the rest of the
file stays as it is. It is one undo step and nothing is written until you save; a file that
is not open is opened first (in the background, the diff keeps the focus). The diff then
reloads and shows what is left. The same is the command **Local History: Restore Hunk**
(palette, File menu, also in the diff's right-click menu): it acts on the selected lines,
else on the hunk at the cursor. If you typed in the file after the diff was built the
restore is refused and the diff reloads — try again.

Without the diff view (`diff.web_view` off) the history diff is a text tab; put the caret
inside a hunk (below its `@@` line) and run *Local History: Restore Hunk*. Reopen the diff to
see what is left.
