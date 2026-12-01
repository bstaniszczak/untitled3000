# Projects inside WSL

Untitled 3000 runs on Windows, but a project can live inside a Linux distribution of WSL
(`\\wsl.localhost\Ubuntu-22.04\home\me\project`). This page collects what works there and
how; details are on the linked pages.

## Opening a WSL project

- **Ctrl+K, Ctrl+O** — the quick list has a **Linux (WSL)** section: every distribution's
  root (`Ubuntu-22.04: /`) and, for a running one, its user folders
  (`Ubuntu-22.04: /home/me`). **Browse…** (the first entry) opens the Windows folder dialog
  with **Linux** in its left pane. See [Opening a folder](getting-started.md#opening-a-folder-incl-wsl).
- `projects.pinned_roots` adds your own entries, e.g.
  `[{"path": "//wsl.localhost/Ubuntu-22.04/home/me/projects", "name": "Ubuntu projects"}]`.
- A **stopped** distribution is shown as *not running*; opening it starts it (a few
  seconds) — the editor stays responsive. If the last project was in WSL, the editor starts
  with an empty window and switches to the project once the distribution is up.
- One spelling everywhere: `\\wsl$\Ubuntu\…` and `//wsl.localhost/Ubuntu/…` become
  `\\wsl.localhost\Ubuntu\…` (recent projects, sessions and tabs are never doubled).
- Files changed outside the editor are found by **polling** (Windows sends no change
  notifications for WSL); Goto Anything's index needs **Refresh** in the Files pane after big
  changes made outside the editor. Deleting goes **past the Recycle Bin** (there is none
  there) after a second confirmation.

## Git

The editor runs **the distribution's own git** (`wsl.exe -d <distro> --cd <linux path> git …`):
about ten times faster than Git for Windows over `\\wsl.localhost`, with your WSL
`~/.gitconfig`, SSH keys, credential helper and hooks — the same git as in a WSL terminal.
*Git: Show Git Commands* shows these calls. Each call costs ~0.3 s for starting `wsl.exe`.

- git must be installed in the distribution; otherwise the editor says so once and uses Git
  for Windows (slower).
- A push that needs a password or an SSH passphrase fails at once with a readable message
  (the editor never waits for a prompt): log in / add the key to `ssh-agent` in a WSL
  terminal and retry. An `ssh-agent` started from `~/.bashrc` is not seen.
- `git.wsl_mode`: `"inside"` (default) or `"windows"` (always Git for Windows; then
  `git.trust_wsl_repositories` keeps it from refusing such repositories as "dubious
  ownership" — only inside a [trusted folder](settings.md#trusted-folders)). More: [Git — Projects inside WSL](git.md#projects-inside-wsl).

## Code review (GitHub / GitLab)

- **GitLab**: `glab` **inside the distribution** (`forge.glab_wsl_mode: "inside"`, the
  default) — install it there and log in once in a WSL terminal: `glab auth login`.
- **GitHub**: the **Windows** `gh` and its login (`forge.gh_wsl_mode: "windows"`, the
  default); `"inside"` uses a `gh` installed and logged in inside the distribution.
- Missing CLI inside → one notice and the Windows one is used.
- **Check Out** of a GitHub pull request uses the distribution's git (not `gh pr checkout`).
  More: [Code review — Projects inside WSL](code-review.md#projects-inside-wsl).

## Language servers

The language servers (basedpyright, ruff) run **on Windows** and read the project through
`\\wsl.localhost` — completion, problems, go to definition, rename work, but analysing a big
project is slower than on a Windows drive. A virtual environment created inside WSL (its
`bin/python` is a Linux program the Windows side cannot run) may not be picked up, so
imports of installed packages can show as unresolved; stubs and settings: [Code
intelligence](language-servers.md). For a docker compose project the container's packages
can be copied for the language servers (docker runs inside the distribution, the copy is
kept on Windows): [Docker](docker.md#container-packages-for-projects-inside-wsl).

## Terminal and Claude Code

A WSL project's terminal opens the distribution's login shell in the project's Linux folder
(`wsl.exe -d <distro> --cd …`), and *Terminal: New Claude Code* runs the distribution's own
`claude` — see [Terminal and Claude Code](terminal.md#projects-inside-wsl).

## Not yet

- **Debugging** a program inside WSL (the debugger starts the project's interpreter on
  Windows).
- Running language servers inside the distribution.
