# Update check and What's new

User side: [Update notices and what's new](../user/updates.md). Releases themselves:
[Packaging → Releases](packaging.md#releases).

## Pieces

| module | what |
|---|---|
| `services/update_check.py` | wx-free: the request, release selection, state, interval, "notify once" |
| `core/changelog.py` | wx-free: Keep a Changelog parsing — sections, `newer_than`, `stamp` |
| `ui/updates.py` | `UpdateNotifier` (`app.updates`): scheduling, status-bar notices, `UpdateDialog` |
| `ui/commands/app_cmds.py` | `help.check_for_updates`, `help.whats_new` |
| `tools/release_check.py` | by hand before a release: tag vs version, changelog section, `--stamp` |

## The request

`UpdateChecker.check_blocking(state)` (or `await check(state)`, which runs it with
`asyncio.to_thread`) makes **one** request with `urllib.request` — no new dependency:

* `GET https://api.github.com/repos/<repo>/releases/latest` — GitHub's newest release that
  is neither a draft nor a pre-release. With `updates.include_prereleases`:
  `/releases?per_page=10`, and `select_release` takes the **highest SemVer** among the
  non-drafts (`core/semver.py`, the plugin manager's module — pre-release ordering
  included), not the newest date. Tags that are not versions are ignored.
* Headers: `User-Agent: Untitled3000/<__version__>`, `Accept: application/vnd.github+json`,
  `X-GitHub-Api-Version`; **no token**, nothing about the user. Timeout 10 s.
* `If-None-Match: <ETag>` when the state holds an ETag *for the same URL* and the release
  it described: `304` reuses that release (`CheckResult.cached`) and does not count against
  the anonymous rate limit (60 requests per hour per IP).
* `404` (repository missing or private) → `no_release`, not an error. Anything else that
  fails (connection, timeout, other HTTP status, rate limit, malformed JSON, more than
  2 MB) → `error` with a short reason. `last_check` moves on in every case, so a failure is
  retried at the next interval, not at every start.
* TLS: the default context; when it holds no CA certificates (a frozen build whose OpenSSL
  looks in the build machine's folders) the usual system bundles are loaded.

The result (`CheckResult.status`): `update` (newer than `__version__`), `current`,
`no_release`, `error`. A development build (`__version__` = `0.2.0.dev0`, PEP 440) is
compared as the pre-release `0.2.0-dev.0`: older than `0.2.0`, newer than `0.1.1`
([Packaging → Releases](packaging.md#releases)).

## Scheduling and state

* `__main__` calls `app.updates.start()` once the first window is shown (not with
  `--bench-startup` / `--self-test`): two `dispatcher.call_later` timers, nothing else on
  the startup path. After 2 s `note_running_version` (What's new), after 15 s
  `background_check`.
* `background_check` runs at most once per start (`auto_done`), only with `updates.check`,
  and only when `is_due` — `updates.check_interval_hours` (clamped to at least
  `MIN_INTERVAL_HOURS` = 6) have passed since `last_check`, or that time lies in the future.
  The request runs on the AsyncRuntime (`run_async`), the result comes back through the
  `Dispatcher`.
* `UpdateState` lives in `GlobalState.misc["updates"]` (`state.json`, saved with the global
  state when a window closes): `last_check`, `etag` + `etag_url`, `release` (the release of
  the last `200`, for `304`s), `last_notified`, `last_seen`. When a check finishes only its
  own fields are written back (`last_seen` / `last_notified` may have changed meanwhile).
* Background result: `update` and `should_notify` (newer, and not the version in
  `last_notified`) → `set_status_action("Untitled 3000 vX is available — click for
  details")`, then `last_notified` = X. Everything else is logged at INFO only — never a
  dialog, never an error in the status bar.
* `help.check_for_updates` (`check_now`) ignores the switch and the interval and reports
  every outcome: status message (latest / no release), `UpdateDialog` (update), `show_error`
  ("Could not reach GitHub: …").
* `UpdateDialog`: the release body as written (Markdown in a read-only text control),
  **Download** = `pick_asset(assets, sys.platform, platform.machine())` (`…setup.exe`,
  `.AppImage`, `.dmg`; one naming this CPU preferred) or the release page, **Release
  Notes** = the release page. Links go to `ui.updates.open_url` (the browser).

## What's new

* `note_running_version`: `last_seen` missing → first install, store `__version__`, show
  nothing. `__version__` newer than `last_seen` (and `help.show_whats_new`) →
  "Updated to vX — click for what's new". `last_seen` becomes `__version__` either way.
* The click reads `CHANGELOG.md` in the background and opens it in the docs viewer with
  `changelog.newer_than(text, last_seen, __version__)` — the preamble, the sections after
  the last seen version up to the running one, and the link reference definitions (so
  `## [0.2.0]` heading links still resolve). The docs viewer shows such text through
  `MainFrame.open_docs(path, text=…)` → `DocsPage.navigate(…, text=…)` →
  `MarkdownPreview.show_file(…, text=…)`; links resolve against `path`, Back / Forward show
  the file itself.
* `help.whats_new` opens the whole file. `ui.updates.changelog_path()` =
  `docs_dir().parent / "CHANGELOG.md"`: the repository root from source; in a frozen build
  the spec ships it next to `docs/` (`datas`), so it works offline. A missing file is a
  status message, not an error.

## Testing

* `tests/services/test_update_check.py` — a fake GitHub API (`http.server` on 127.0.0.1 in
  a thread): latest / list answers, ETag + 304, 404, 500, rate limit, malformed JSON, a slow
  answer (timeout), an unreachable port; pure tests for selection (drafts, pre-release
  opt-in, SemVer order), the interval minimum, "notify once", assets per OS.
* `tests/core/test_changelog.py`, `tests/test_release_check.py` — parsing, `newer_than`,
  stamping (CRLF kept, compare links moved), the release checks.
* `tests/ui/test_updates.py` — `UpdateNotifier.make_checker` replaced by a fake: the
  notice + click → dialog, once per version, interval / switch, silent errors, the manual
  command's outcomes, the dialog's content and buttons, What's new after an update / first
  install / switched off, `help.whats_new` with and without the file.

No test talks to the real GitHub; the GUI fixture never calls `app.updates.start()`.
