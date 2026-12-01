"""Update notices and "What's new" (GUI side of :mod:`untitled3000.services.update_check`).

* **Background check** — :meth:`UpdateNotifier.start` (called once the window is up, never
  on the startup path) schedules one check :data:`CHECK_DELAY_S` seconds later, at most
  once per start and only when ``updates.check`` is on and ``updates.check_interval_hours``
  have passed. A newer release ends in one subtle, clickable status-bar message (once per
  version); a click opens :class:`UpdateDialog` (release notes, Download, Release Notes —
  links open in the browser, nothing is downloaded or installed). Failures are logged at
  INFO and never shown.
* **Help: Check for Updates…** — :meth:`UpdateNotifier.check_now`: the same request right
  away, with an answer in every case.
* **What's new** — after an update (the running version is newer than the last one that
  ran) a status-bar message opens ``CHANGELOG.md`` cut down to the versions since then;
  a first install shows nothing. **Help: What's New** opens the whole changelog.

State (:class:`~untitled3000.services.update_check.UpdateState`) lives in the global state
file (``GlobalState.misc["updates"]``), saved with it when a window closes.
"""

from __future__ import annotations

import logging
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import wx

from untitled3000 import __version__
from untitled3000.core import semver
from untitled3000.core.async_bridge import run_async

if TYPE_CHECKING:
    from untitled3000.services.update_check import CheckResult, Release, UpdateState
    from untitled3000.ui.app import Application
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)

STATE_KEY = "updates"  # GlobalState.misc
CHECK_DELAY_S = 15.0  # after the window is up: startup, session restore and indexing first
WHATS_NEW_DELAY_S = 2.0
NOTICE_TIMEOUT_S = 300.0  # the clickable status message stays this long (or until replaced)


def changelog_path() -> Path:
    """``CHANGELOG.md`` next to the docs: the repository root from source, the bundle's
    resource folder in an installed build (the spec ships it with ``docs/``)."""
    from untitled3000.core.paths import docs_dir

    return docs_dir().parent / "CHANGELOG.md"


def open_url(url: str) -> None:
    """Open a link in the browser — http / https / mailto only (tests replace this)."""
    from untitled3000.ui.external import open_external

    open_external(url)


def show_release_dialog(
    parent: wx.Window | None, release: Release, current: str, repo: str
) -> None:
    """The "update available" dialog, modal (tests replace this)."""
    with UpdateDialog(parent, release, current, repo) as dlg:
        dlg.ShowModal()


class UpdateNotifier:
    def __init__(self, app: Application) -> None:
        self.app = app
        self.checking = False
        self.auto_done = False  # the background check ran (or was skipped) this start
        self.last_result: CheckResult | None = None

    # -- state --------------------------------------------------------------------------------
    @property
    def state(self) -> UpdateState:
        from untitled3000.services.update_check import UpdateState

        return UpdateState.from_json(self.app.state.misc.get(STATE_KEY))

    def _store(self, state: UpdateState) -> None:
        self.app.state.misc[STATE_KEY] = state.to_json()

    def _setting(self, key: str, default: Any) -> Any:
        return self.app.settings.get(key, default)

    @property
    def repository(self) -> str:
        from untitled3000.services.update_check import DEFAULT_REPOSITORY

        repo = str(self._setting("updates.repository", DEFAULT_REPOSITORY) or "").strip()
        return repo or DEFAULT_REPOSITORY

    def _frame(self) -> MainFrame | None:
        return self.app.active_window()

    # -- startup ------------------------------------------------------------------------------
    def start(self) -> None:
        """Called once the first window is shown: What's new soon, the update check later."""
        d = self.app.dispatcher
        d.call_later(WHATS_NEW_DELAY_S, self.note_running_version)
        d.call_later(CHECK_DELAY_S, self.background_check)

    def background_check(self) -> None:
        """The automatic check: once per start, only when switched on and due."""
        if self.auto_done:
            return
        self.auto_done = True
        if not bool(self._setting("updates.check", True)):
            log.info("update check: switched off (updates.check)")
            return
        from untitled3000.services.update_check import is_due

        interval = self._setting("updates.check_interval_hours", 24)
        if not is_due(self.state, time.time(), interval):
            log.info("update check: not due yet (updates.check_interval_hours)")
            return
        self._run(manual=False)

    def check_now(self) -> bool:
        """Help: Check for Updates… — runs regardless of the interval and the switch."""
        frame = self._frame()
        if self.checking:
            if frame is not None:
                frame.set_status_message("Already checking for updates…")
            return False
        if frame is not None:
            frame.set_status_message("Checking for updates…", timeout=0)
        return self._run(manual=True)

    # -- the request --------------------------------------------------------------------------
    def make_checker(self) -> Any:
        """The service object for one check (tests replace this, or ``API_BASE``)."""
        from untitled3000.services import update_check as uc

        return uc.UpdateChecker(
            current=__version__,
            repository=self.repository,
            include_prereleases=bool(self._setting("updates.include_prereleases", False)),
            api_base=uc.API_BASE,
        )

    def _run(self, *, manual: bool) -> bool:
        checker = self.make_checker()
        self.checking = True

        def done(outcome: tuple[CheckResult, UpdateState]) -> None:
            self.checking = False
            result, new = outcome
            # only the request's fields: last_seen / last_notified may have changed meanwhile
            self._store(
                replace(
                    self.state,
                    last_check=new.last_check,
                    etag=new.etag,
                    etag_url=new.etag_url,
                    release=new.release,
                )
            )
            self.last_result = result
            self._apply(result, manual=manual)

        def failed(exc: BaseException) -> None:
            self.checking = False
            log.info("update check failed: %s", exc)
            if manual:
                frame = self._frame()
                if frame is not None:
                    frame.show_error(f"Could not reach GitHub: {exc}")

        rt, disp = self.app.runtime, self.app.dispatcher
        run_async(rt, disp, checker.check(self.state), on_done=done, on_error=failed)
        return True

    def _apply(self, result: CheckResult, *, manual: bool) -> None:
        frame = self._frame()
        release = result.release
        if result.status == "error":
            log.info("update check: could not reach GitHub: %s", result.error)
            if manual and frame is not None:
                frame.show_error(f"Could not reach GitHub: {result.error}")
            return
        if result.status == "no_release" or release is None:
            log.info("update check: no release information for %s", self.repository)
            if manual and frame is not None:
                frame.set_status_message(
                    f"No release information found for {self.repository}", timeout=8
                )
            return
        if result.status == "current":
            log.info("update check: %s is the latest (newest release %s)", __version__, release.tag)
            if manual and frame is not None:
                frame.set_status_message(f"You have the latest version ({__version__})", timeout=8)
            return
        log.info("update check: %s is available (running %s)", release.tag, __version__)
        if manual:
            self._mark_notified(release)
            if frame is not None:
                frame.set_status_message("")
                self.show_release(frame, release)
            return
        from untitled3000.services.update_check import should_notify

        if should_notify(self.state, release, __version__):
            self._mark_notified(release)
            self.notify(release)

    def _mark_notified(self, release: Release) -> None:
        self._store(replace(self.state, last_notified=str(release.version)))

    def notify(self, release: Release) -> None:
        """The one subtle status-bar notice; a click opens the dialog."""
        frame = self._frame()
        if frame is None:
            return
        frame.set_status_action(
            f"Untitled 3000 v{release.version} is available — click for details",
            lambda: self.show_release(frame, release),
            timeout=NOTICE_TIMEOUT_S,
        )

    def show_release(self, frame: MainFrame | None, release: Release) -> None:
        if frame is not None and not frame:
            frame = self._frame()
        show_release_dialog(frame, release, __version__, self.repository)

    # -- what's new ---------------------------------------------------------------------------
    def note_running_version(self) -> None:
        """After an update: one "Updated to vX" notice (``help.show_whats_new``); the
        running version becomes the last seen one. A first install shows nothing."""
        state = self.state
        last = state.last_seen
        if last == __version__:
            return
        self._store(replace(state, last_seen=__version__))
        if last is None or not semver.is_newer(__version__, last):
            return  # first run (or a downgrade): nothing new to tell
        if not bool(self._setting("help.show_whats_new", True)):
            return
        frame = self._frame()
        if frame is None:
            return
        frame.set_status_action(
            f"Updated to v{__version__} — click for what's new",
            lambda: self.show_whats_new(frame, since=last),
            timeout=NOTICE_TIMEOUT_S,
        )

    def show_whats_new(self, frame: MainFrame | None, *, since: str | None = None) -> None:
        """The changelog in the docs viewer: all of it, or only the versions after
        ``since`` (up to the running one)."""
        if frame is not None and not frame:
            frame = self._frame()
        if frame is None:
            return
        path = changelog_path()
        if since is None:
            if path.is_file():
                frame.open_docs(path)
            else:
                frame.set_status_message("No changelog in this build (CHANGELOG.md is missing)")
            return

        async def read() -> str | None:
            import asyncio

            def load() -> str | None:
                try:
                    return path.read_text(encoding="utf-8")
                except OSError:
                    return None

            return await asyncio.to_thread(load)

        def done(text: str | None) -> None:
            if not frame:
                return
            if text is None:
                frame.set_status_message("No changelog in this build (CHANGELOG.md is missing)")
                return
            from untitled3000.core.changelog import newer_than

            frame.open_docs(path, text=newer_than(text, since, __version__))

        run_async(self.app.runtime, self.app.dispatcher, read(), on_done=done)


class UpdateDialog(wx.Dialog):
    """A newer release: its notes (Markdown as written), Download and Release Notes."""

    def __init__(self, parent: wx.Window | None, release: Release, current: str, repo: str) -> None:
        super().__init__(
            parent,
            title="Update Available",
            style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER,
        )
        import platform

        from untitled3000.services.update_check import pick_asset

        self.release = release
        page = release.html_url or f"https://github.com/{repo}/releases/tag/{release.tag}"
        self.asset = pick_asset(release.assets, sys.platform, platform.machine())
        self.page_url = page
        self.download_url = self.asset.url if self.asset is not None else page

        outer = wx.BoxSizer(wx.VERTICAL)
        gap = self.FromDIP(12)
        self.heading = wx.StaticText(self, label=f"Untitled 3000 v{release.version} is available")
        self.heading.SetFont(self.heading.GetFont().Scaled(1.3).Bold())
        outer.Add(self.heading, 0, wx.ALL, gap)
        when = f", published {release.published_at[:10]}" if release.published_at else ""
        title = f" — {release.name}" if release.name and release.name != release.tag else ""
        self.info = wx.StaticText(self, label=f"You have v{current}{when}{title}.")
        outer.Add(self.info, 0, wx.LEFT | wx.RIGHT, gap)
        self.notes = wx.TextCtrl(
            self,
            value=release.body.strip() or "(no release notes)",
            style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_RICH2,
            size=self.FromDIP(wx.Size(620, 340)),
        )
        outer.Add(self.notes, 1, wx.EXPAND | wx.ALL, gap)
        hint = (
            f"Download opens {self.asset.name} in your browser"
            if self.asset is not None
            else "Download opens the release page in your browser"
        )
        self.hint = wx.StaticText(self, label=f"{hint}; nothing is installed automatically.")
        self.hint.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_GRAYTEXT))
        outer.Add(self.hint, 0, wx.LEFT | wx.RIGHT, gap)

        buttons = wx.BoxSizer(wx.HORIZONTAL)
        self.download_btn = wx.Button(self, label="&Download")
        self.download_btn.SetToolTip(self.download_url)
        self.download_btn.Bind(wx.EVT_BUTTON, lambda e: self._open(self.download_url))
        self.page_btn = wx.Button(self, label="&Release Notes")
        self.page_btn.SetToolTip(self.page_url)
        self.page_btn.Bind(wx.EVT_BUTTON, lambda e: self._open(self.page_url))
        close = wx.Button(self, wx.ID_CANCEL, label="Close")
        buttons.Add(self.download_btn, 0, wx.RIGHT, self.FromDIP(8))
        buttons.Add(self.page_btn, 0, wx.RIGHT, self.FromDIP(8))
        buttons.Add(close)
        self.download_btn.SetDefault()
        outer.Add(buttons, 0, wx.ALL | wx.ALIGN_RIGHT, gap)
        self.SetSizerAndFit(outer)
        self.CentreOnParent()

    def _open(self, url: str) -> None:
        open_url(url)
        if self.IsModal():
            self.EndModal(wx.ID_OK)
