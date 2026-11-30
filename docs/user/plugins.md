# Plugins

Plugins add commands, key bindings, menu entries and settings to the editor. Some come
built in (**Line Tools**: *Edit: Sort Lines*, *Edit: Reverse Lines*, *Edit: Remove
Duplicate Lines*); others you install from a **git repository** — there is no store, a
plugin is just a repository with version tags. Writing one:
[plugin author guide](../dev/plugins.md).

All plugin commands are in the palette (**Ctrl+Shift+P**, type `Plugins`) and in
**Preferences** (Manage Installed Plugins, Install from URL…, Check for Updates, Show Log).

> **Trust.** A plugin is someone else's code running inside the editor with *your* rights:
> it can read and change files, start programs and use the network. Install only plugins
> you trust. The editor helps you stay in control: nothing is installed or updated without
> you asking, every install is pinned to a version tag, and the source URL and version are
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
`vim` needs editor 0.2.0 or newer. Formatting **on save** and installing
a plugin straight from that repository with **Plugins: Install from URL…** come with the
next editor version (the repository's README describes it); until then the repository's
README explains how to install a plugin by hand.

## Installing

**Plugins: Install from URL…** asks for the repository:

| You type | Installs |
|---|---|
| `https://github.com/someone/plugin` | the newest version tag (`v1.4.0`), pre-releases skipped |
| `https://github.com/someone/plugin v1.2.0` | exactly that tag |
| `https://github.com/someone/plugin branch:main` | the branch (it moves — only when you want the latest work) |
| `D:\work\my-plugin` or `file:///D:/work/my-plugin` | a local repository (same rules) |
| `https://example.com/plugin-1.0.0.zip` | a zip archive (no updates) |

The editor clones the repository with git (setting `git.path`, else git on PATH) into a
temporary folder, checks the plugin (its `plugin.json`, its name, the editor version it
needs, that its code is there) and only then moves it to
`%APPDATA%\Untitled3000\plugins\<name>\` and enables it. If anything fails you get the
reason in the status bar and nothing is left behind. Without git, GitHub and GitLab
repositories are downloaded as a zip archive of the tag instead.

A new plugin's commands appear at once; its code runs only when you first use one of them
(or when a file of the syntax it is for is opened), so plugins don't slow down the start of
the editor.

The installed list is `%APPDATA%\Untitled3000\plugins.json` (name, source URL, the tag or
branch it is pinned to, version, enabled).

## Managing

**Plugins: Manage Installed Plugins** lists the built-in and installed plugins with their
version, pinned tag / branch, source and state (*running*, *not loaded yet*, *disabled*,
*failed*, *invalid*). Pick one for its actions:

- **Disable / Enable** — takes effect at once, no restart: a disabled plugin is stopped and
  everything it added (commands, key bindings, menu entries, highlights) disappears; it
  stays installed. Also: **Plugins: Disable Plugin…** / **Enable Plugin…**. Built-in
  plugins can be disabled too.
- **Update** — see below.
- **Reload** — stop it, re-read it from disk, start it again (after editing a plugin).
- **Uninstall** — asks first, stops the plugin, moves its folder to the Recycle Bin and
  removes it from the list (**Plugins: Uninstall Plugin…**).
- **Open Folder** — the plugin's folder in Explorer (**Plugins: Open Plugins Folder** opens
  the folder of all installed plugins).

## Updates

About 20 s after the start (`plugins.check_updates`, `plugins.check_updates_delay_s`) the
editor asks the repositories of your plugins for newer version tags in the background —
nothing is downloaded and no plugin is changed. If there are any you see **one** message in
the status bar: *"2 plugins have updates — click here or run Plugins: Update Plugins"*.
Click it (or run **Plugins: Update Plugins…** and pick *Update all* or one plugin) to update:
the new tag is cloned and checked first; only then it replaces the old version and the
plugin is restarted. A broken update never replaces a working plugin.

- **Plugins: Check for Updates** checks right away.
- A plugin pinned to a pre-release tag (`v2.0.0-rc.1`) is offered newer pre-releases too;
  others only releases.
- A plugin installed from a branch is offered an update when the branch has new commits.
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
| `plugins.check_updates` | `true` | background update check after the start |
| `plugins.check_updates_delay_s` | `20` | how long after the start |
| `plugins.auto_update` | `false` | install found updates right away |

A plugin's own settings live under its name, e.g. `"line_tools": {"case_sensitive": false}`
in your user settings; the defaults are listed in the
[settings reference](reference/settings.md#built-in-plugins) (built-in plugins) or in the
plugin's documentation.
