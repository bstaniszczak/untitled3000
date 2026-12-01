# Git

When a file or the open folder is inside a **git repository**, Untitled 3000 shows what
changed and lets you stage, commit, switch branches and talk to remotes without leaving the
editor. Everything is done by the `git` command line (set `git.path`, else the one on
`PATH`; the installed Windows editor brings **MinGit**, the minimal Git for Windows, used
when neither is there — macOS uses the system's git / Xcode Command Line Tools, Linux the
distribution's). The editor never runs git on the window's thread, so
typing is never slowed down by it. `git.enabled: false` turns all of it off.

## In the editor

| What | How it looks / how to use it |
|---|---|
| **Change bars** | a thin bar next to the text: **green** added lines, **blue** modified lines, a **red** arrow where lines were deleted — your *unsaved* text compared with the staged (index) version of the file, updated a moment after you stop typing. Untracked files have no bars (the file tree marks them). `git.gutter` |
| Next / previous change | **Alt+F5** / **Alt+Shift+F5** jump between the bars (wrap around) |
| **Inline blame** | after the end of the caret line: `Marcin, 3 days ago · Fix things` (author, when, commit subject); lines you changed but did not commit show `You · not committed yet`. It appears when you stop typing and only in the active tab. *Git: Toggle Inline Blame* switches it for the window; `git.blame_inline` is the default |
| Stage / unstage / discard the change at the caret | **Ctrl+K, Ctrl+S** stage hunk, **Ctrl+K, Ctrl+Shift+S** unstage hunk, **Ctrl+K, Ctrl+Z** discard hunk (asks first). Hunks come from the *saved* file — save first |
| Whole file | *Git: Stage File*, *Unstage File*, *Discard File Changes…* (Git menu / palette) |
| Diff | *Git: Diff File* opens the unified diff of the saved file (index → file) in a read-only tab; *Git: Diff File (Staged)* shows what is staged (last commit → index) |

![A diff tab opened by Git: Diff File: added lines in green, removed lines in red, hunk headers with the enclosing class](images/git-diff.png)

## File tree

Files and folders in the Files pane are coloured by their status: **modified** (yellow),
**added** / **untracked** (green), **deleted** (red), **renamed** (green), **merge conflict**
(red), **ignored** (dimmed). A folder takes the colour of its most important changed file,
so changed files are easy to find even in collapsed folders. The colours are theme keys
(`git_tree_modified`, `git_tree_added`, `git_tree_untracked`, `git_tree_deleted`,
`git_tree_renamed`, `git_tree_conflicted`, `git_tree_ignored`).

## Changes pane

**Ctrl+Shift+G** (*View: Toggle Changes Pane*) shows the pane for the repository of the
active tab (or of the open folder). Like every pane it can be docked anywhere, floated or
stacked as a tab.

![The Changes pane below the file tree: the branch with Fetch / Pull / Push, staged, changed and untracked files, the commit message box; the file tree colours the changed files and the editor shows change bars](images/git-changes.png)

- **Header**: repository and branch with ahead ↑ / behind ↓ counts (and `MERGING`,
  `REBASING 2/5` … during an operation); click the branch to switch. Buttons **Fetch**,
  **Pull**, **Push**, **↻** (refresh) and **Cancel** while a fetch / pull / push runs
  (progress also in the status bar).
- **Sections**: *Merge Conflicts*, *Staged Changes*, *Changes*, *Untracked*. Expand a file to
  see its hunks and diff lines (green `+`, red `-`).
- **Stage / Unstage / Discard** act on the selection — select sections, files, hunks or
  individual `+`/`-` lines (Ctrl+click / Shift+click to select several). The same actions
  are in the right-click menu; **Space** stages (unstages in *Staged Changes*), **Delete**
  discards. Discarding always asks; deleting an untracked file needs an explicit
  confirmation.
- **Enter** / double-click opens the file at that hunk / line; *Diff* opens the diff tab.
- **Commit box**: type the message (several lines are fine) and press **Ctrl+Enter** or
  *Commit*. **Amend** replaces the last commit and fills in its message. If a hook (for
  example `pre-commit`) rejects the commit, its full output appears under the button.

The status refreshes by itself after saves, after every git command the editor runs, when
files change in the project, when you come back to the window, and every few seconds while
the window is active (`git.status_poll_seconds`) — so a commit made in a terminal shows up
too.

## Branches and remotes

- The status bar shows the branch (`main ↑1 ↓2`); click it, or **Ctrl+K, Ctrl+G**
  (*Git: Switch Branch…*), for a list of local and remote branches. Choosing a remote branch
  (`origin/feature`) checks out the local `feature`, created to track it if needed.
  *+ Create New Branch…* (or *Git: Create Branch…*) creates one at the current commit and
  switches to it.
- When the branch has a GitHub pull request / GitLab merge request, the field also shows it
  (`feature/x · #12 ✓ approved · 2 threads`); a click then offers a menu — see
  [Code review](code-review.md).
- *Git: Fetch* (all remotes, prunes deleted branches), *Git: Pull* (merge or rebase as your
  git config says), *Git: Push* (the first push of a new branch sets its upstream). Sign-in
  prompts of Git Credential Manager work as usual; git never waits for a terminal prompt.
- `git.fetch_interval_minutes` fetches in the background (off by default).

## Merge conflicts

Files with conflicts are listed under *Merge Conflicts*. In the editor the conflict blocks
are coloured: **ours** (the upper part, green tint), **theirs** (the lower part, blue tint),
the base of a `diff3` block (grey) and the marker lines.

- *Git: Next / Previous Merge Conflict* (**Ctrl+K, Ctrl+N** = next) jumps between blocks.
- *Git: Accept Ours (Current)*, *Accept Theirs (Incoming)*, *Accept Both* resolve the block
  at the caret — one undo step each.
- When you remove the last conflict markers of a file and save it, **saving stages it**
  (marks it resolved; `git.stage_resolved_on_save`). Only files that had markers in the
  tab count: a conflict without markers — a binary file, or a file changed on one side and
  deleted on the other — is never staged by saving; use *Mark as Resolved (Stage)* in the
  pane, which also asks if the open tab still has markers.
- When every conflict is resolved, **Commit** concludes the merge even if the result has no
  changes against the current branch (nothing staged).

## Which git commands ran?

*Git: Show Git Commands* lists the git commands the editor ran (and the `gh` / `glab` calls
of code review), newest first. Each entry shows:

- **the command itself** first — `git status --porcelain=v2 …`, `glab api projects/…` (too
  long for the line: shortened in the middle, so its start and its end stay visible);
- on the right the time, how long it took and the result (`ok`, `failed · exit 128`,
  `timeout` …); a failed one is marked **✗** and drawn in the error colour;
- below it the **first error line** of a failed command and **where it ran**: the folder
  (`D:\…\project`) or, inside WSL, `WSL Ubuntu-22.04 · /home/…/project`.

Rest the mouse on an entry to see everything about it: the whole command (wrapped), the
folder, the exit code, the duration and the end of its error output. Choose one to copy the
command line — paste it into a terminal to see exactly what the editor did.
`git.command_log_size` sets how many are kept.

For a project inside WSL the copied command reads like
`wsl.exe -d Ubuntu-22.04 --cd /home/me/project git status --porcelain=v2 …` — the git that
really ran (see below); pasted into a Windows terminal it does the same. The environment
the editor passes to it (and its own small wrapper script) is never part of the log.

## Projects inside WSL

(Overview of everything WSL: [Projects inside WSL](wsl.md).)

For a project opened from a Linux distribution (`\\wsl.localhost\Ubuntu-22.04\home\me\…`)
the editor runs **the distribution's own git** (through `wsl.exe`), not Git for Windows over
the file share:

- It is much faster where it matters: the status (file tree colours, Changes pane,
  refreshed every few seconds) takes ~0.3 s instead of 3–4 s.
- It is the same git as in your WSL terminal: its `~/.gitconfig`, SSH keys, credential
  helper and hooks apply. Install git in the distribution (`sudo apt install git`) and set
  up keys / credentials there.
- It never waits for input: a password prompt, an SSH key passphrase without an agent or a
  new host key confirmation make the command fail with git's message instead of hanging
  (log in / add the key in a WSL terminal, then retry). Note that the editor does not start
  a login shell, so an ssh-agent started from `~/.bashrc` is not seen.
- Cancelling a fetch / pull / push (or a timeout) stops git inside the distribution too.
- If git is not installed in the distribution (or `wsl.exe` fails), the editor says so once
  and uses Git for Windows over `\\wsl.localhost` instead (slower).

`git.wsl_mode`: `"inside"` (default) or `"windows"` (always Git for Windows; then
`git.trust_wsl_repositories` keeps it from refusing those repositories as "dubious
ownership" — for the [trusted folder](settings.md#trusted-folders) that holds the
repository only, not the whole distribution). Code review of such projects: see [Code review](code-review.md#projects-inside-wsl).

## Repositories in folders you have not trusted

A repository's own configuration (`.git/config`) and hooks come with the folder. In a
folder that is not [trusted](settings.md#trusted-folders) the editor's git therefore runs
with that configuration made harmless, so a plain status refresh never starts a program
the folder names:

- the repository's hooks do not run (also not on commit); the file system monitor
  (`core.fsmonitor`), filters, textconv, external diff and merge drivers it defines are
  off — files that depend on such a filter may show their raw content or another status;
- its credential helpers, ssh command, askpass and gpg program are replaced by yours (or
  the standard ones); remotes that are local folders or `ext::` are refused;
- submodules are not recursed into (the status shows only a submodule's new commits, not
  its modified files);
- there is no background fetch (`git.fetch_interval_minutes`): fetch with a click.

The same applies to the git that `gh` / `glab` start. Trusting the folder (**Project:
Trust This Folder**) lifts all of it.

## Settings

All under `git` (see the [settings reference](reference/settings.md)): `enabled`, `path`,
`gutter`, `blame_inline`, `fetch_interval_minutes`, `status_debounce_ms`,
`status_poll_seconds`, `stage_resolved_on_save`, `command_log_size`,
`trust_wsl_repositories`, `wsl_mode`.

## Not yet (later milestones)

History / log view, stash, tags, rebase / cherry-pick, a 3-way merge view and per-word diffs
are not part of the editor yet. Submodules are shown but not managed.
