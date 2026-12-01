# Code review: pull requests and merge requests

Untitled 3000 works with **GitHub pull requests** and **GitLab merge requests** (gitlab.com
and self-hosted GitLab) of the repository you have open: list them, see their checks and
reviews, check one out, read review comments right at their lines, reply, resolve, comment
on a line or a range of lines, apply suggested changes, and submit a review (approve /
request changes / comment). Everything is in the **Code Review** menu.

## What you need

- **GitHub**: the GitHub CLI `gh` (<https://cli.github.com>, e.g.
  `winget install GitHub.cli`), logged in once: run `gh auth login` in a terminal.
- **GitLab**: the GitLab CLI `glab` (<https://gitlab.com/gitlab-org/cli>, e.g.
  `winget install GLab.GLab`), logged in once: `glab auth login` (for a self-hosted server:
  `glab auth login --hostname git.example.com`).

The editor uses your existing CLI login. It never asks for, stores or shows a token, and it
never installs anything: when a CLI is missing or not logged in, the Code Review pane says
so and shows what to run (then press ↻ or run any Code Review command — it tries again).
If the CLI is not on PATH, set `forge.gh_path` / `forge.glab_path` in the settings.

### Projects inside WSL

(Overview of everything WSL: [Projects inside WSL](wsl.md).)

For a project inside a Linux distribution (`\\wsl.localhost\<distro>\…`):

- **GitLab**: by default the editor uses the `glab` installed **in that distribution**
  (`forge.glab_wsl_mode: "inside"`) — install it there and log in once in a WSL terminal
  (`glab auth login`). If it is missing there, the editor says so once and uses the Windows
  `glab`. `"windows"` = always the Windows one.
- **GitHub**: by default the **Windows** `gh` and its login (`forge.gh_wsl_mode:
  "windows"`); set `"inside"` to use a `gh` installed and logged in inside the distribution.
- **Check Out** of a GitHub pull request in such a project does not use `gh pr checkout`
  (it would run Git for Windows over the share): the editor fetches the pull request with
  the distribution's git and switches to its branch (a fork's becomes a local branch named
  like its head branch that pushes to the fork).
- *Git: Show Git Commands* lists these calls as `glab api …` with `WSL <distro> · <folder>`
  below; the copied command is `wsl.exe -d <distro> --cd … glab api …`.

## Which host?

The repository's remote decides: the remote of the current branch, else `origin`, else the
first other remote that points at a known host. `github.com` and `gitlab.com` are known;
add **GitHub Enterprise** servers to `forge.github_hosts` and **self-hosted GitLab**
servers to `forge.gitlab_hosts` (host names; a host whose name starts with `gitlab.` is
recognised without a setting). HTTPS and SSH remotes both work, also nested GitLab groups
(`group/subgroup/project`). The window's repository is the open project's (else the active
tab's).

## The status bar

After the git branch, the status bar shows the **current branch's** pull / merge request:
`feature/x · #12 ✓ approved · ✓ checks · 2 threads · review: 1 pending` (draft / merged /
closed, the review decision, checks or pipeline, unresolved threads, your pending review).
Click it for a menu: show it in the Code Review pane, open it in the browser, or switch the
branch. It is loaded in the background when a project opens and reloaded after a checkout
and every `forge.refresh_seconds` (default 120) while the window is active;
`forge.status_bar: false` turns this off (then nothing runs until you open the pane or use a
command).

## The Code Review pane

**Code Review: Toggle Pull Requests Pane** (**Ctrl+K, Ctrl+P**) — titled *Pull Requests*
on GitHub, *Merge Requests* on GitLab; dockable like every pane (by default on the right).
Every mark and status line it uses is explained in the
[legend](#legend-marks-and-statuses):

- the repository (or why code review is not available, with the CLI's hint);
- a filter: *Open*, *Waiting for my review*, *Mine*, *Review requested*, *Assigned to me*,
  *Closed*, *Merged*; ↻ reloads; *Create…*; *Load more* for the next page;
- a line above the list says what is going on: *Loading…* the first time a filter is
  chosen; *Updating…* when you come back to a filter — its last list shows at once while
  the fresh one loads (GitLab answers "unchanged" cheaply then); *No merge requests
  match …* for an empty answer; and when loading fails, **why** (with the CLI's hint) and
  **Retry** — the list is empty then, never the rows of the filter before;
- the list — the current branch's one is first, bold, marked ●;
- buttons for the selected one: *Browser*, *Check Out*, *Ready* / *Draft*, *Merge…*;
- its details: state, author, branches, labels, reviewers and their verdicts, approvals
  (GitLab: "approvals: 1 of 2"), checks / pipeline jobs with links, the description
  (Markdown, shown safely: no HTML or images from it, only its web and e-mail links work),
  **Files changed** (see below), **every review thread** — also outdated
  ones — with *open* / *reply* /
  *resolve* links, and the conversation with *add a comment* and *edit* / *delete* for
  your own comments.

**Files changed** lists every file of the pull / merge request: A / M / D / R (added,
modified, deleted, renamed — `old → new`), `+added -deleted` lines and 💬 the number of
review threads in it. *diff* shows the file's changes as the forge has them, in a read-only
tab — works for any pull / merge request, checked out or not — with its review threads and
new comments on any line, removed lines included (see *Comments in the diff*). *open* (only for the checked-out
one) opens the file from your working tree at its first unresolved thread (else at its first
change), with the threads shown inline (see *Review comments in the editor*).

*open* on a thread goes to its line in the file. An **outdated** thread (made on an older
version of the code) opens at the line it was made on, mapped to today's file, with a note
in the status bar.

## Review requests waiting for you

The editor looks for pull / merge requests **waiting for your review** in the background —
on every GitHub and GitLab host your `gh` / `glab` is logged in to, across **all**
repositories, not just the open one. *Waiting* means: it is open, you are a requested
reviewer, and you have no current review or approval of your own. When the author asks you
again (a re-request, e.g. after new commits), it is waiting again.

- **The counter** in the status bar, `3 to review`, counts them across all repositories (it
  takes no room while nothing waits). Click it for a menu: *Show the N Waiting Here* (the
  ones of this repository in the pane), *All Waiting for My Review…*, *Refresh Review
  Requests*.
- **In the Pull / Merge Requests pane**, the ones of this repository come right after the
  current branch's, **bold** and marked ◆ — also when they are not on the loaded page (with
  the *Open* and *Review requested* filters). The filter **Waiting for my review** shows only
  them, and the caption says how many (`Pull Requests (2 to review)`).
- **Code Review: Go to Review Request Waiting for Me…** — a quick panel with all of them
  (repository, number, title; author, why, when). One of this repository opens in the pane,
  one of another repository in the browser. **Code Review: Show Pull Requests Waiting for
  My Review** shows the pane with the filter; **Code Review: Refresh Review Requests**
  looks now.
- **A notification** when a new one starts waiting is off by default:
  `forge.review_notify: "status"` shows a notice in the status bar (click it for the quick
  panel), `"desktop"` also a desktop notification. The first look after the editor starts
  only learns what is there and announces nothing.

How it decides, per host:

- **GitHub**: one search, `review-requested:@me` — requests to **you and to your teams**
  (`forge.review_team_requests: false` = only requests to you personally,
  `user-review-requested:@me`). A request to you personally always counts (GitHub removes
  it when you submit a review and adds it again when you are re-requested). A request only
  through a team does not count once your latest review (approve, request changes or
  comment) is at the pull request's current commit.
- **GitLab** (gitlab.com and self-hosted, the hosts `glab` is logged in to): the merge
  requests that list you as a reviewer, then your reviewer state (*reviewed*, *requested
  changes* and *approved* = done; a re-request makes it *unreviewed* again) and your
  approval — an approval that a push reset counts as waiting again. Older GitLab versions
  without reviewer states: waiting until you approve.

It runs every `forge.review_poll_seconds` (default 300 = 5 minutes, at least 60; 0 = never),
starting a few seconds after the window opens — never while it starts. It uses your CLI
login only. GitLab answers *not modified* to an unchanged list, so a quiet inbox costs one
small request per host. When a host fails (offline, rate limited, server error) the editor
waits longer before trying it again (twice as long each time, at most an hour) and keeps the
last answer. When `gh` / `glab` is missing or not logged in, it simply does not look there:
no error dialog; **Code Review: Go to Review Request Waiting for Me…** says why in the
status bar. For a project inside WSL, the
distribution's `glab` (and `gh` with `forge.gh_wsl_mode: "inside"`) is used too.

## Creating a pull / merge request

**Code Review: Create Pull Request…** (or *Create…* in the pane) opens a dialog for the
**current branch**: the target branch (default: the repository's default branch), the title
(default: the last commit's subject), the description (default: the rest of the last
commit's message), *Create as draft*, reviewers and labels (optional, comma separated;
GitHub teams as `org/team`). The branch must be on the remote: if it has no upstream
branch, or commits that are not pushed yet, you are asked **"Push it and create?"** —
nothing is pushed without asking. Afterwards it is selected in the pane and you can open it
in the browser. Reviewers or labels that could not be set are reported; the pull request
exists by then.

## Checking out, ready / draft, merging

- **Check Out** (pane button, or **Code Review: Check Out Pull Request…**, which offers the
  open ones when the pane is hidden): GitHub runs `gh pr checkout` (inside WSL: plain git,
  see [above](#projects-inside-wsl)); GitLab fetches the
  branch (a fork's merge request becomes a local branch `mr/<n>`). With uncommitted changes
  in the working tree you are asked first.
- **Ready / Draft**: **Code Review: Mark Ready for Review** / **Convert to Draft** (GitLab:
  the `Draft:` title prefix).
- **Merge…**: asks explicitly, with the method — merge commit, squash or rebase (GitLab:
  merge or squash) — and whether to delete the source branch; it warns about drafts,
  conflicts, failing or running checks and missing approvals. The merge is refused by the
  host if the pull request changed since it was loaded.

These act on the pane's selection when the pane is shown, else on the current branch's.

## Review comments in the editor

For the files of the **current branch's** pull / merge request (check it out first), every
review thread is shown **below its line** — author, time, the comment, replies, suggested
changes as a highlighted block — on a **tinted background with a coloured stripe** on the
left (the bubble's colour, so it never looks like code), with a bubble in the margin next to
the line numbers. A click on the bubble offers *Reply*, *Resolve*, *Apply Suggestion*, *Edit*,
*Delete* and *Open in Browser*. Theme keys: `review_marker` (bubble + stripe),
`review_background`, `review_author`, `review_dim`.
Threads are placed on the current version of the file — also when you have edited it since,
or have unsaved changes — and move with their lines while you type. When the commented line
itself changed, or the thread is *outdated*, it is shown dimmed at the nearest line with a
note. **Resolved** threads are hidden; **Code Review: Show Resolved Threads** shows them
(one line each) in this window (default: `forge.show_resolved_threads`).
`forge.threads_in_editor` chooses `"full"` (default), `"compact"` (one line per thread)
or `"off"`.

**Click the bubble** in the margin (or **Code Review: Thread Actions…**) for the thread's
actions: *Reply…*, *Resolve* / *Unresolve*, *Apply Suggestion*, *Edit* / *Delete My
Comment*, *Open in Browser*. The same as commands on the caret's line: **Code Review: Reply
to Thread…**, **Resolve / Unresolve Thread**, **Apply Suggestion**, **Edit My Comment…**,
**Delete My Comment…**. **Alt+F6** / **Alt+Shift+F6** go to the next / previous thread (this
file, then the other files of the pull request).

**Suggestions** (```` ```suggestion ```` blocks; GitLab also ```` ```suggestion:-1+2 ````):
*Apply Suggestion* replaces the commented lines in the editor as **one undo step**; if the
code changed since the suggestion was made you are asked first. Review the change and
commit it yourself.

## New comments

Put the caret on a line — or select several lines for a **multi-line comment** — and run
**Code Review: Comment on Line / Selection…** (**Ctrl+K, Ctrl+C**, or *Comment on Line /
Selection…* in the editor's right-click menu). Write the comment
(Markdown; ```` ```suggestion ```` blocks work) and choose:

- **Add Single Comment** — published at once;
- **Start a Review** / **Add to Review (n pending)** — collected in your pending review,
  visible only to you until you submit it.

**GitHub only accepts comments on lines inside the diff** (changed lines and the few lines
around them; a range must stay within one block of changes); GitLab also accepts other lines
of a changed file. A line you changed locally and did not push cannot be commented on (it is
not what reviewers see) — the status bar says why. Comments on the pull request as a whole:
*add a comment* in the pane, or **Code Review: Add Conversation Comment…**.

## Comments in the diff

The *diff* tab of a file (**Files changed** → *diff* in the pane) is a review view of its
own, like the *Files changed* page on GitHub / GitLab — for the checked-out pull / merge
request and for any other one:

- **Review threads** are shown below their diff lines, on both sides, with the same bubble
  and actions as in the file (*Reply*, *Resolve* / *Unresolve*, *Edit* / *Delete*, *Open in
  Browser*). An outdated thread is shown only where this diff still has the line it was
  made on (same side, same line, same text); the others are in the pane. They are read
  again whenever the pull / merge request reloads.
- **New comments**: put the caret on a line or select lines, then **Code Review: Comment
  on Line / Selection…** (**Ctrl+K, Ctrl+C**, or the right-click menu) — or simply **click
  the margin** left of a line (inside a selection of several lines: comments on the
  selection; on a line with threads the bubble's menu has *New Comment on This Line…*).

Which side a comment goes to follows the line it is on:

| Line in the diff | Commented side | GitHub | GitLab |
|---|---|---|---|
| `-` removed | the **old** version (base) | `side: LEFT` | `old_line` |
| `+` added | the **new** version (head) | `side: RIGHT` | `new_line` |
| ` ` unchanged | the new version | `side: RIGHT` | `old_line` + `new_line` |

So **comments on deleted lines** are possible here (the file in your working tree no longer
has them). A multi-line comment may start on a removed line and end on an added one (the
two ends keep their own sides), but it must stay within one hunk (one `@@` block); file and
hunk header lines cannot be commented on. **Suggested changes** (```` ```suggestion ````)
replace lines of the new version, so they work only when both ends are on the new side —
on the old side the comment box says so and such a comment is not posted. *Apply
Suggestion* from a diff tab opens the file and applies it there (only for the checked-out
pull / merge request).

Before a comment is posted the editor checks that the pull / merge request has no newer
commits than the diff you see. If it has, nothing is posted and you are offered to
**refresh the diff** (then comment again); **Code Review: Refresh** also brings open diff
tabs up to date. For a pull / merge request that is not checked out, comments from the
diff are single comments (*Start a Review* is offered for the checked-out one only, where
**Submit Review** works).

## Reviews

- **Code Review: Start Review** — start a pending review (also started by *Start a Review*
  in the comment box). The status bar shows `review: n pending`.
- **Code Review: Submit Review…** — the verdict **Comment**, **Approve** or **Request
  changes**, and a summary (optional for Approve). Without pending comments this is a
  review of its own — e.g. a plain approval.
- **Code Review: Discard Pending Review…** — delete the pending review and its comments
  (asks first).

### GitHub vs. GitLab

| | GitHub | GitLab |
|---|---|---|
| pending review | a pending review | your draft notes |
| verdicts | Comment, Approve, Request changes | Comment, Approve (*Request changes* is not in GitLab's API: the dialog disables it) |
| un-approve | — (dismissing needs admin rights) | **Code Review: Revoke Approval (GitLab)** |
| comment on unchanged lines | only inside the diff | any line of a changed file |
| comment on removed lines | in the diff tab (`LEFT`) | in the diff tab (`old_line`) |
| suggestions | ```` ```suggestion ```` | also ```` ```suggestion:-A+B ```` (lines above / below) |
| draft | draft pull request | `Draft:` title prefix |

## Legend: marks and statuses

What the marks and status texts of code review mean, by where you see them.

**The list in the Code Review pane**

| Mark | Meaning |
|---|---|
| **●** before the number, bold | the pull / merge request of the **current branch** (the one checked out). It is always the first row, whatever the filter — also under *Closed* or *Mine* |
| **◆** before the number, bold | **waiting for your review** (see [Review requests waiting for you](#review-requests-waiting-for-you)); these come right after the ● row |
| `[draft]`, `[merged]`, `[closed]` after the title | a draft, or not open any more |
| *Loading…* | the first load of this filter; nothing to show yet |
| *Updating…* | the rows are the last answer for this filter, the fresh one is on its way |
| *Could not load “Filter”: why* + **Retry** | loading failed (the reason in the error colour, with the CLI's hint); the list stays empty, Retry loads it again |
| *No pull requests match “Filter”.* | the answer was empty (*Waiting for my review*: *No pull requests of this repository are waiting for your review.*) |
| caption *Pull Requests (2 to review)* | this repository's ones waiting for you |

**The pane's header**: `GitHub · owner/repo` (or `GitLab · group/project`); below it what
is running, *Refresh failed: …*, or *Your pending review: N comment(s)*. *Loading…* while
the repository opens; otherwise why code review is not available, with the CLI's hint.

**The details page**

| Mark | Meaning |
|---|---|
| **A** / **M** / **D** / **R** / **C** before a file | added, modified, deleted, renamed (`old → new`), copied |
| `+12 -3` (or `binary`) | lines added / deleted in the file |
| **💬 N** after a file | N review threads on this file |
| ✓ / ✗ / … before a check or pipeline job | passed / failed / running (`-`: another state) |
| *checked out* (green) after the state | it is the current branch's |
| *Files changed loading…* | the file list is still being read |
| *resolved by …*, *outdated (made on line N of an older version)*, *pending* after a thread's place | the thread's state; outdated and resolved threads are dimmed |

**The status bar**

| Text | Meaning |
|---|---|
| `#12` after the branch | the current branch's pull / merge request; then `draft`, `merged` or `closed` |
| `✓ approved`, `✗ changes requested`, `review required` | the review decision (open ones only) |
| `✓ checks`, `✗ checks`, `… checks` | checks / pipeline passed, failed, running |
| `2 threads` | unresolved review threads |
| `review: 1 pending` | comments in your pending review, not visible to others yet |
| **`N to review`** (its own field) | pull / merge requests waiting for your review **across all repositories** and hosts; not shown while nothing waits. Click: the menu of [Review requests waiting for you](#review-requests-waiting-for-you) |

**Review threads in the editor and in the diff tab**

| Mark | Meaning |
|---|---|
| speech bubble in the margin (next to the line numbers) | the line has review threads; click it for the thread's actions. In a diff tab a click on a line *without* a bubble starts a new comment there |
| **▌** stripe on the left of the tinted block below a line | a review thread (annotation), never code |
| **●** first line of a thread | an open thread |
| **○** | an outdated thread (made on an older version of the code), dimmed |
| **✓** | a resolved thread (one line; shown only with *Show Resolved Threads*) |
| **↳** | a reply |
| `│` lines under *Suggested change (Code Review: Apply Suggestion):* | the suggested code |
| `(+2 replies)`, `· suggestion` | compact mode (`forge.threads_in_editor: "compact"`) and resolved threads: hidden replies, a suggestion inside |
| *— the commented line changed since* | the thread sits at the nearest line, dimmed |
| *(pending)* | a comment of your pending review |
| *… (N more lines in the Code Review pane)* | a long comment, shortened; the pane shows all of it |

**Git: Show Git Commands** (also lists the `gh` / `glab` calls of code review)

| Mark | Meaning |
|---|---|
| **✗** before the command, error colour | the command failed or timed out |
| `12:03:04 · 85 ms · ok` on the right | when it started · how long it took (`ms`, from 10 s on `s`) · the result: `ok`, `failed · exit 128`, `failed`, `timeout`, `cancelled` |
| `running…` | still running |
| the line below | where it ran (the folder, or `WSL <distribution> · /path`), after the first error line of a failed one |

## Settings

| Setting | Default | |
|---|---|---|
| `forge.enabled` | `true` | off = never run `gh` / `glab` |
| `forge.gh_path`, `forge.glab_path` | `""` | the CLI executables (empty = PATH) |
| `forge.gh_wsl_mode`, `forge.glab_wsl_mode` | `"windows"`, `"inside"` | which CLI a project inside WSL uses: the Windows one or the one installed in the distribution ([above](#projects-inside-wsl)) |
| `forge.github_hosts`, `forge.gitlab_hosts` | `[]` | GitHub Enterprise / self-hosted GitLab hosts |
| `forge.refresh_seconds` | `120` | how often the current branch's pull / merge request is reloaded while the window is active (0 = by hand: **Code Review: Refresh**) |
| `forge.list_limit` | `30` | pull / merge requests per page of the list |
| `forge.status_bar` | `true` | show the current branch's pull / merge request in the status bar (loads it in the background) |
| `forge.threads_in_editor` | `"full"` | review threads below their lines: `"full"`, `"compact"`, `"off"` |
| `forge.show_resolved_threads` | `false` | also show resolved threads in the editor |
| `forge.review_poll_seconds` | `300` | how often to look for review requests waiting for you (at least 60; 0 = never) |
| `forge.review_team_requests` | `true` | GitHub: also requests to your teams; `false` = only to you personally |
| `forge.review_notify` | `"off"` | announce a new one: `"off"`, `"status"` (status bar) or `"desktop"` (also a desktop notification) |

Every `gh` / `glab` command the editor runs is listed with the git commands
("Git: Show Git Commands"), so you can see exactly what was done.
