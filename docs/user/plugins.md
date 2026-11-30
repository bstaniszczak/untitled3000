# Plugins

Plugins add commands, key bindings, menu entries and settings to the editor. Some come
built in (**Line Tools**: *Edit: Sort Lines*, *Edit: Reverse Lines*, *Edit: Remove
Duplicate Lines*); others you install from a **git repository** — there is no store, a
plugin is just a repository with version tags. Writing one:
[plugin author guide](../dev/plugins.md).

All plugin commands are in the palette (**Ctrl+Shift+P**, type `Plugins`) and in
**Preferences** (Manage Installed Plugins, Install from URL…, Check for Updates, Update All
Plugins, Show Log).

> **Trust.** A plugin is someone else's code running inside the editor with *your* rights:
> it can read and change files, start programs and use the network. Install only plugins
> you trust. The editor helps you stay in control: nothing is installed or updated without
> you asking, every install stays on a version tag until you
> update it, and the source URL and version are
> shown in **Plugins: Manage Installed Plugins**.

## Our plugins

The plugins we maintain live in one repository,
**[untitled3000-plugins](https://github.com/mstaniszczak/untitled3000-plugins)** — one folder
per plugin, each with its own README, changelog and version tags (`<plugin>/vX.Y.Z`):

| Plugin | What it does | Author | Latest |
|---|---|---|---|
| [`black_format`](https://github.com/mstaniszczak/untitled3000-plugins/tree/main/black_format) | formats Python files with your project's **black** (*Python: Format with black*) | [mstaniszczak](https://github.com/mstaniszczak) | 0.1.0 |
| [`isort_format`](https://github.com/mstaniszczak/untitled3000-plugins/tree/main/isort_format) | sorts Python imports with your project's **isort** (*Python: Sort imports (isort)*) | [mstaniszczak](https://github.com/mstaniszczak) | 0.1.0 |
| [`vim`](https://github.com/mstaniszczak/untitled3000-plugins/tree/main/vim) | **Vim emulation**: normal / insert / replace / visual modes, motions, operators and text objects with counts, registers, `.` repeat, macros, marks, the jump and change lists, Vim search and the `:` command line (ranges, `:s`, `:g`, `:norm` …); see its README | [pstankiewicz](https://github.com/pstankiewicz) | 0.1.0 |

`black_format` and `isort_format` run the tool of your project (its version and
configuration), also inside WSL, and change only the lines that differ, in one undo step.
`vim` needs editor 0.2.0 or newer. Install one with **Plugins: Install from URL…** and the
repository's URL followed by `#` and the plugin's folder:

```
https://github.com/mstaniszczak/untitled3000-plugins#vim
https://github.com/mstaniszczak/untitled3000-plugins#black_format
https://github.com/mstaniszczak/untitled3000-plugins#isort_format
```

That installs the plugin's newest version (its tags are `vim/v0.1.0`, `vim/v0.2.0` …); add
a tag for a given version: `https://github.com/mstaniszczak/untitled3000-plugins#vim v0.1.0`.
Formatting **on save** comes with a later version of `black_format` / `isort_format`.

## Installing

**Plugins: Install from URL…** asks for the repository:

| You type | Installs |
|---|---|
| `https://github.com/someone/plugin` | the newest version tag (`v1.4.0`), pre-releases skipped |
| `https://github.com/someone/plugin v1.2.0` | exactly that tag (also `tag:v1.2.0`) |
| `https://github.com/someone/plugin branch:main` | the branch (it moves — only when you want the latest work) |
| `https://github.com/someone/plugins#vim` | the plugin in folder `vim` of a repository of several plugins, at its newest tag `vim/vX.Y.Z` |
| `https://github.com/someone/plugins path:vim` | the same, written out (`path:tools/vim` for a deeper folder; the tags are still `vim/…`) |
| `https://github.com/someone/plugins#vim tag:v0.1.0` | that plugin at its tag `vim/v0.1.0` (writing `tag:vim/v0.1.0` works too) |
| `https://github.com/someone/plugins#vim branch:main` | that plugin from a branch |
| `… prefix:vim-` | the plugin's tags have another prefix (`vim-v1.0.0`); rarely needed |
| `D:\work\my-plugin` or `file:///D:/work/my-plugin` | a local repository (same rules) |
| `https://example.com/plugin-1.0.0.zip` | a zip archive (no updates) |

The editor clones the repository with git (setting `git.path`, else git on PATH) into a
temporary folder, checks the plugin (its `plugin.json`, its name, the editor version it
needs, that its code is there) and only then moves it to
`%APPDATA%\Untitled3000\plugins\<name>\` and enables it. If anything fails you get the
reason in the status bar and nothing is left behind. Without git, GitHub and GitLab
repositories are downloaded as a zip archive of the tag instead.

**Repositories of several plugins** (a *monorepo*, like ours): each plugin is a folder named
after the plugin, with its own version tags `<folder>/vX.Y.Z`. The editor fetches only that
plugin's folder at that plugin's tag (a separate, minimal clone per plugin) and puts its
contents into `plugins\<name>\` like any other plugin, so plugins of one repository can be
at different versions and are updated one by one.

A new plugin's commands appear at once; its code runs only when you first use one of them
(or when a file of the syntax it is for is opened), so plugins don't slow down the start of
the editor.

The installed list is `%APPDATA%\Untitled3000\plugins.json` (name, source URL, the tag or
branch it is installed from, version, enabled; for a plugin of a monorepo also its folder
`subdir` and tag prefix `tag_prefix`; the installed `commit`; `pinned` when you pinned it).

## Managing

**Plugins: Manage Installed Plugins** lists the built-in and installed plugins with their
version, source as `repository › folder @ tag` (e.g.
`github.com/mstaniszczak/untitled3000-plugins › vim @ v0.1.0`; `@ branch main` for a
branch), *pinned*, a known update and the state (*running*, *not loaded yet*, *disabled*,
*failed*, *invalid*). The first entry is **Update all (N)** when updates are known, else
**Check for Updates**. Pick a plugin for its actions:

- **Disable / Enable** — takes effect at once, no restart: a disabled plugin is stopped and
  everything it added (commands, key bindings, menu entries, highlights) disappears; it
  stays installed. Also: **Plugins: Disable Plugin…** / **Enable Plugin…**. Built-in
  plugins can be disabled too.
- **Update** — to the newest version, see below.
- **Choose Version…** (**Plugins: Choose Plugin Version…**) — the plugin's version tags,
  newest first (pre-releases too): pick one to update or **downgrade** to it. Any version
  but the newest also **pins** the plugin there, so an update check (or
  `plugins.auto_update`) does not move it back; picking the newest unpins it.
- **Pin at vX.Y.Z / Unpin** (**Plugins: Pin Plugin Version…**, **Plugins: Unpin
  Plugin…**) — a pinned plugin stays at its version: no update notices, and *Update all* and
  `plugins.auto_update` leave it alone. You can still update it by hand (that unpins it) or
  choose another version.
- **Reload** — stop it, re-read it from disk, start it again (after editing a plugin).
- **Uninstall** — asks first, stops the plugin, moves its folder to the Recycle Bin and
  removes it from the list (**Plugins: Uninstall Plugin…**).
- **Open Folder** — the plugin's folder in Explorer (**Plugins: Open Plugins Folder** opens
  the folder of all installed plugins).

## Updates

About 20 s after the start (`plugins.check_updates`, `plugins.check_updates_delay_s`) and
then every **12 hours while the editor stays open** (`plugins.check_interval_hours`, at
least 1) the editor asks the repositories of your plugins for newer version tags in the
background — nothing is downloaded and no plugin is changed. For a plugin of a monorepo
only its own tags count (`vim/v0.2.0` is an update of `vim`, never of `black_format`). If
there are any you see **one** message in the status bar: *"2 plugins have updates — click
here to see what changed and update"* (a later check repeats it only when it finds
something new). Click it (or run **Plugins: Show Plugin Updates**) for the list:

- **Update all (N)** — install every update in the list;
- one row per plugin, `old → new` (e.g. `v0.1.0 → v0.2.0`), with a link to the new
  version's `CHANGELOG.md` (GitHub / GitLab repositories). Pick a plugin to **update** it,
  **open its CHANGELOG** in the browser or **choose another version**.

An update clones the new tag and checks it first; only then it replaces the old version and
the plugin is restarted. A broken update never replaces a working plugin.

- **Plugins: Check for Updates** checks right away; **Plugins: Update All Plugins** checks
  (when needed) and installs every update.
- A plugin installed at a pre-release tag (`v2.0.0-rc.1`) is offered newer pre-releases
  too; others only releases.
- A plugin installed from a branch is offered an update when the branch has new commits.
- **Pinned** plugins are never checked or updated automatically.
- Updates are never installed without you — unless you turn on `plugins.auto_update`; then
  the status bar still says what was updated.

## When a plugin misbehaves

Errors in a plugin never break the editor: the failing command / plugin is stopped, the
status bar says so once, and the details (with the Python traceback) are in
**Plugins: Show Log** — a tab that keeps showing new entries while it is open. A plugin
that fails while starting is marked *failed* until you reload or re-enable it. Disable it
if it keeps getting in the way.

## Settings

| Setting | Default | Meaning |
|---|---|---|
| `plugins.check_updates` | `true` | background update checks (after the start, then periodically) |
| `plugins.check_updates_delay_s` | `20` | how long after the start |
| `plugins.check_interval_hours` | `12` | then again every this many hours while the editor runs (at least 1) |
| `plugins.auto_update` | `false` | install found updates right away |

A plugin's own settings live under its name, e.g. `"line_tools": {"case_sensitive": false}`
in your user settings; the defaults are listed in the
[settings reference](reference/settings.md#built-in-plugins) (built-in plugins) or in the
plugin's documentation.
