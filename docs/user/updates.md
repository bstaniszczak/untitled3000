# Update notices and what's new

Untitled 3000 can tell you when a newer version is published, and shows what changed after
you update. It never downloads or installs anything by itself — updating stays your step
([Installing and updating](install.md)).

## Update notices

A while after the editor starts (never during startup), it asks GitHub once whether a newer
release of Untitled 3000 exists. When there is one, the status bar says so, quietly and once
per version:

> Untitled 3000 vX.Y.Z is available — click for details

Click the message for the release: its notes, **Download** (opens the installer for your
system in the browser — the `…-setup.exe` on Windows, the `.AppImage` on Linux, the `.dmg`
on macOS; the release page when there is none) and **Release Notes** (the release page on
GitHub). Then install it the usual way.

**Help: Check for Updates…** asks right away (also when the automatic check is off) and
always answers: *You have the latest version (X)*, the release dialog, or *Could not reach
GitHub: …* with the reason.

Without a network, or when GitHub does not answer, nothing is shown: the editor writes a
line to its log (**Help: Open Log File**) and tries again after the interval.

### Settings

| setting | default | |
|---|---|---|
| `updates.check` | `true` | the automatic check; `false` = only **Help: Check for Updates…** |
| `updates.check_interval_hours` | `24` | at most this often (and at most once per start); the minimum is 6 |
| `updates.include_prereleases` | `false` | also offer pre-releases (`0.3.0-rc.1`), not only stable versions |
| `updates.repository` | `mstaniszczak/untitled3000` | where the releases are looked up; only for testing |

To turn the automatic check off, put this into your user settings
(**Preferences: Open User Settings**):

```jsonc
{ "updates": { "check": false } }
```

### Privacy

One anonymous HTTPS request to `api.github.com` per interval —
`GET /repos/mstaniszczak/untitled3000/releases/latest` (with pre-releases:
`/releases?per_page=10`). No account, no token, no identifier: the only details sent are
the generic `User-Agent: Untitled3000/<version>` and, after the first answer, the
answer's `ETag` (so an unchanged answer costs nothing). GitHub sees your IP address, as
for any web request. The time of the last check, that `ETag`, the release it described and
the last version announced are kept in your data folder (`state.json`).

## What's new

After you update, the status bar says once:

> Updated to vX.Y.Z — click for what's new

Click it to read the changelog of the versions since the one you ran before, in the
documentation tab. A fresh installation shows nothing. `help.show_whats_new: false`
switches the message off.

**Help: What's New** shows the whole changelog (`CHANGELOG.md`, shipped with the editor, so
it works offline) at any time, newest version first.
