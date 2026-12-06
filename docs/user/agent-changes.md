# Agent changes: review what Claude Code changed

When Claude Code (running in the editor's terminal, see [Claude Code](claude-code.md))
changes your files, the **Agent changes** pane lists every file changed since a
**checkpoint**. Open a file as a diff — its content at the checkpoint against its text now —
and **accept** or **revert** the change: the whole file, all files, or one hunk / some lines.
Everything stays on your computer.

## Checkpoints

A checkpoint is a snapshot of where the project stood. The list always says "changed since
this checkpoint". One is taken:

- **before every prompt the editor sends to Claude Code** (the prompt box, *Claude ▸ Explain
  this* and the other presets): the editor takes the checkpoint first and types the prompt
  only after it is stored (a prompt is never lost: if the checkpoint takes longer than 20
  seconds or fails, the prompt is sent anyway);
- **before every prompt you type straight into Claude Code** in the editor's terminal:
  Claude Code waits until the checkpoint is stored (at most 8 seconds) before it works on
  the prompt. A prompt the editor sends gets one checkpoint, not two;
- **when Claude Code finishes a turn** — Claude Code itself tells the editor. Without that
  signal (see below) the editor guesses it for a prompt it sent: Claude Code back at its
  empty prompt, nothing printed for a moment. That guess comes from what the terminal shows,
  the same one that decides when a waiting prompt is typed; a long pause in the middle of a
  turn can look like an end;
- **when you ask**: *Agent: New Checkpoint* (Claude menu → *New Checkpoint*, or the pane's
  button).

How the editor learns about prompts you type and about the end of a turn: when it starts
Claude Code in its terminal, it passes two Claude Code **hooks** on the command line
(`--settings`): Claude Code then tells the editor, over a local connection with a secret
only that session knows, when a prompt is submitted and when a turn ends. **Nothing is
written to Claude Code's settings files** (neither yours nor the project's), and a Claude
Code you start elsewhere is not affected. This needs a Claude Code version with HTTP hooks;
Claude Code may also hold hooks back until you trust the folder (its first-run question).
Without them — an older Claude Code, an untrusted folder, a terminal profile that passes its
own `--settings` (the editor then leaves it alone), or `agent_changes.cli_hooks` set to
`false` — everything works as before: checkpoints only before the prompts the editor sends
(take one yourself with *Agent: New Checkpoint* before typing a prompt), and the guessed
turn end. The setting applies to Claude Code terminals started after the change.

The newest 20 checkpoints per project are kept (`agent_changes.keep_checkpoints`). The
setting `agent_changes.enabled` (default `true`) turns the automatic checkpoints and the
file watching off; the pane and your own checkpoints keep working.

## The pane

*Agent: Show Changes* (Claude menu → *Agent Changes*, View menu → *Agent Changes*) shows the
pane at the bottom. On top: **Since** — the checkpoint the list starts from, newest first
(time, why it was taken, the start of the prompt); until you pick one it is the last
"before a prompt" (or manual) checkpoint, so after Claude Code's turn the list shows what
that turn changed. Each row: the file, *added* / *modified*
/ *deleted*, lines added / removed, and — when a revert is not possible — why.

- **Enter** or a **double click** opens the file's diff tab (`DIFF: name (agent 14:02)`).
- The buttons and the right-click menu: **Accept file**, **Revert file**, **Accept all**,
  **Revert all**, **New checkpoint**, **Refresh**.
- Notes at the top say when there is no checkpoint yet, when more than 1000 files changed
  (only the first 1000 are listed), when the search for changed files in a WSL or network
  project stopped early (see Limits) and when local history is off.

## Accept or revert

**Accept** means "this change is fine": the file leaves the list and stays as it is. In a
diff tab, *Accept hunk* / *Accept lines* accept part of a file; the rest stays listed.
*Accept file* always takes the file as it is **on disk**; *Accept hunk / lines* is refused
while the file's tab has unsaved edits (save or discard them first), and for a file whose
content cannot be shown as text exactly (accept the whole file instead).

**Revert** puts the file back the way it was at the checkpoint:

- a file **open in a tab** changes in the tab — one undo step, not saved (Save writes it,
  Undo takes it back), like restoring from local history;
- a revert into an open tab keeps the tab's line endings: when the agent only changed
  line endings (LF ↔ CRLF), close the tab and revert the file to get the exact bytes back;
  a tab with unsaved edits is not reverted into (save or discard them first);
- a file that is **not open** is written on disk; the text it replaces is kept in the
  local history first (*Local History: Show File History* finds it as *Before discard*);
- a file the agent **created** is deleted to the recycle bin after one question for all
  such files;
- **nothing is overwritten or deleted without a copy**: when the local history cannot keep
  the content being replaced (history is off, the file is bigger than
  `history.max_file_kb`, the history failed) or a deleted file cannot go to a recycle bin
  (network drives, WSL), those files are left alone and you are asked once for all of them
  whether to revert them anyway, for good;
- in a diff tab, *Revert hunk* / *Revert lines* put back just those lines, into the file's
  tab (a file that is not open is opened first), nothing saved.

The editor asks before a revert when Claude Code is still working on the last prompt (its
next edit could undo yours), and when the content to restore comes from the local history
and may be older than the checkpoint. A file that changed since the list was made is not
touched (refresh and try again). Failures are listed in the pane, the summary goes to the
status bar.

## Limits

- **Who changed what.** Besides what Claude Code proposes in its diff tabs, the editor sees
  changes through the file watcher while Claude Code of the project is connected. The
  watcher cannot tell Claude Code's writes from those of other tools (a build, a formatter,
  git): everything that changed is listed. Ignored files (the project's `exclude` list and
  `.gitignore`) are left out.
- **Revert goes back to the checkpoint**, including the edits *you* made to that file after
  it. Use the hunk / line revert in the diff tab to keep yours.
- **Local history off** (`history.enabled` false): the content before a change is kept in
  memory only, so after a restart those files can no longer be reverted (they stay listed).
- A file whose content at the checkpoint is not known (e.g. a file that was not tracked by
  git and not read), or whose old content is no longer available (pruned from the local
  history, kept in memory only before a restart, or recorded by an older version of the
  editor in a way it can no longer read), is listed without a revert, and its diff tab
  says so instead of showing the whole file as added.
- **Several repositories in one project.** A checkpoint records the git state of the
  project's repository and of the repositories inside the project folder (e.g. `parcels/`,
  `util/`, a submodule) — at most 3 folders deep and 32 repositories; folders the editor
  never looks into (`node_modules`, `.venv`, caches, `history.exclude` names) and
  worktrees of the project's own repository are skipped. Each file
  is compared with the commit of the innermost repository holding it. A repository deeper
  than that, or one created in the last minute, is not looked into: its files behave as in
  a folder without git (inside a submodule found that way: no revert).
- **WSL projects and network shares** send no file events. There the editor looks for
  files modified since the newest checkpoint instead: when Claude Code finishes a turn,
  before a prompt typed into Claude Code (with hooks) and whenever the pane refreshes (so the list does not update by itself while Claude Code
  works — press **Refresh**). In WSL the search runs inside the distribution (`find`);
  elsewhere it walks the folder, at most 5 seconds and 100 000 entries — when a search
  stops early, a note says the list may be incomplete. Deleted files are not found this
  way; inside a git repository they show up once the turn ends (the turn-end checkpoint's
  `git status` lists them — not after the agent committed). Git cannot tell who changed a
  file: edits **you** made between the end of a turn and the next prompt, or while the
  editor was closed, are listed too when you pick that older checkpoint (the default list,
  since the last prompt, starts after them). A file in no git repository (neither the
  project folder nor a repository inside it) has no git content to compare with: a changed file is listed, but without the old side
  of the diff and without revert, unless the local history has a version of it from before
  the checkpoint — or it was already changed in an earlier turn.

## This or Claude Code's rewind?

Claude Code's own `/rewind` (Esc Esc) restores its conversation and the files it edited
through its own tools. Use it when you want to undo a whole turn and go on from there in
the conversation. Use the Agent changes pane to **review** files one by one, to keep part
of a change, to see changes made by commands Claude Code ran (which its rewind does not
track), and to see your own edits next to the agent's.

Developer notes: [the model, the store and the UI](../dev/agent-changes.md).
