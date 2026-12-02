"""Review requests waiting for me in the UI (M9; ``services/forge/reviews.py``).

* :class:`InboxController` (``ForgeHub.inbox``, one per app): polls every logged-in GitHub /
  GitLab host in the background — the first poll a few seconds after the first window's
  forge tick (never during startup), then every ``forge.review_poll_seconds`` — on the
  AsyncRuntime loop; results arrive on the GUI thread through the dispatcher. Paused while
  the forge is disabled or the interval is 0; hosts that fail back off (the service). A
  **new** waiting one is announced when ``forge.review_notify`` asks for it.
* :class:`InboxView` (``ForgeBridge.inbox``, one per window): the status-bar counter
  (global across repositories; click → menu), the waiting ones of the window's repository
  for the Pull / Merge Requests pane (sorted to the top, bold), the quick panel over all of
  them.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

from untitled3000.core.async_bridge import Cancellable, run_async
from untitled3000.ui.forge import LazyModule

if TYPE_CHECKING:
    from untitled3000.services.forge.reviews import InboxSnapshot, ReviewInbox, WaitingReview
    from untitled3000.ui.forge import dialogs, model
    from untitled3000.ui.forge.bridge import ForgeBridge
    from untitled3000.ui.forge.hub import ForgeHub
    from untitled3000.ui.main_frame import MainFrame
else:
    dialogs = LazyModule("untitled3000.ui.forge.dialogs")
    model = LazyModule("untitled3000.ui.forge.model")

log = logging.getLogger(__name__)

FIRST_DELAY = 5.0  # s after the first window's forge tick (the UI is up by then)
RESTART_DELAY = 1.0  # s after a settings change
STATUS_FIELD = "reviews"
NOTICE_TIMEOUT = 60.0  # s, the "status" notification


class InboxController:
    """The app's review inbox poll (see the module docstring)."""

    def __init__(self, hub: ForgeHub) -> None:
        self.hub = hub
        self.app = hub.app
        self.snapshot: InboxSnapshot | None = None
        self.listeners: list[Callable[[], None]] = []
        self.polls = 0  # finished polls (tests)
        self._core: ReviewInbox | None = None
        self._timer: Cancellable | None = None
        self._started = False
        self._running = False
        self._queued: bool | None = None  # a poll asked for while one runs (its ``force``)
        self.closed = False

    # -- settings ---------------------------------------------------------------------------
    def interval(self) -> float | None:
        from untitled3000.services.forge.reviews import poll_interval

        return poll_interval(self.app.settings.get("forge.review_poll_seconds", 300))

    def active(self) -> bool:
        """Polling is on: the forge is enabled and the interval is not 0."""
        if self.closed or not self.hub.enabled():
            return False
        v = self.app.settings.get("forge.review_poll_seconds", 300)
        return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0

    # -- scheduling -------------------------------------------------------------------------
    def start(self) -> None:
        """Called on a window's first forge tick: the first poll follows shortly."""
        if self._started or self.closed:
            return
        self._started = True
        self._schedule(FIRST_DELAY)

    def _schedule(self, delay: float) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = None
        if not self.closed:
            self._timer = self.app.dispatcher.call_later(delay, self._due)

    def _due(self) -> None:
        self._timer = None
        if self.active():
            self.poll()
        # else paused: settings_changed() starts it again

    def poll(self, *, force: bool = False) -> None:
        """Poll now (``force``: also hosts in back-off, and read the CLIs' logins again)."""
        if not self.active():
            self._clear()
            return
        if self._running:
            self._queued = bool(self._queued) or force
            return
        core = self.core
        core.set_roots(
            str(fs.git_state.repo.root) for fs in list(self.hub.states.values()) if fs.git_state
        )
        if force:
            core.rediscover()
        self._running = True
        run_async(
            self.app.runtime,
            self.app.dispatcher,
            core.poll(force=force),
            on_done=self._done,
            on_error=self._failed,
        )

    @property
    def core(self) -> ReviewInbox:
        if self._core is None:
            from untitled3000.services.forge.reviews import ReviewInbox

            service = self.hub.service
            self._core = ReviewInbox(service.gh, service.glab, self.hub.settings())
        return self._core

    def _done(self, snap: InboxSnapshot) -> None:
        from untitled3000.services.forge.reviews import new_items

        self._running = False
        self.polls += 1
        if self.closed:
            return
        prev = self.snapshot
        self.snapshot = snap
        self._notify()
        fresh = new_items(prev, snap)
        if fresh:
            self.announce(fresh)
        self._next()

    def _failed(self, exc: BaseException) -> None:
        self._running = False
        self.polls += 1
        log.warning("review request poll failed: %s", exc)
        self._next()

    def _next(self) -> None:
        if self.closed:
            return
        if self._queued is not None:
            force, self._queued = self._queued, None
            self.poll(force=force)
            return
        every = self.interval()
        if every is not None and self.active():
            self._schedule(every)

    def _clear(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        if self.snapshot is not None:
            self.snapshot = None
            self._notify()

    def _notify(self) -> None:
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:
                log.exception("review inbox listener failed")

    # -- events from the hub ----------------------------------------------------------------
    def settings_changed(self) -> None:
        if self._core is not None:
            self._core.update_settings(self.hub.settings())
        if not self.active():
            self._clear()
            return
        if self._started:
            self._schedule(RESTART_DELAY)

    def service_reset(self) -> None:
        """The forge service was replaced (tests: the fake CLIs)."""
        self._core = None

    def logged_in(self, root: str | None = None) -> None:
        """A repository's forge became usable: look again now when no host is polled yet,
        or when ``root`` is in a WSL distribution the inbox has not seen — otherwise a glab
        installed only inside WSL would wait for the next poll (minutes) to be found."""
        if not self._started or not self.active():
            return
        snap = self.snapshot
        if snap is not None and not snap.sources:
            self.poll(force=True)
        elif root is not None and self.core.is_new_distribution(root):
            self.poll()  # set_roots() inside poll() makes it read that distribution's CLIs

    def shutdown(self) -> None:
        self.closed = True
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        self.listeners.clear()

    # -- notification -----------------------------------------------------------------------
    def announce(self, fresh: list[WaitingReview]) -> None:
        """A new one is waiting: ``forge.review_notify`` = "status" → a clickable status-bar
        notice in the active window; "desktop" → also a desktop notification."""
        mode = str(self.app.settings.get("forge.review_notify", "off"))
        if mode not in ("status", "desktop"):
            return
        frame = self._frame()
        if frame is None:
            return
        text = review_notice(fresh)
        view = frame.forge.inbox
        frame.set_status_action(text, view.pick, timeout=NOTICE_TIMEOUT)
        if mode == "desktop":
            show_desktop_notice(frame, text, fresh)

    def _frame(self) -> MainFrame | None:
        wins = [w for w in self.app.windows if w]
        if not wins:
            return None
        return next((w for w in wins if w.is_active()), wins[-1])


def review_notice(fresh: list[WaitingReview]) -> str:
    if len(fresh) == 1:
        w = fresh[0]
        return f"Review requested: {w.repo}{w.ref} {w.title} — click to see it"
    return f"{len(fresh)} new review requests — click to see them"


def show_desktop_notice(frame: MainFrame, text: str, fresh: list[WaitingReview]) -> None:
    """A desktop notification (wx.adv); tests monkeypatch this."""
    try:
        import wx.adv

        msg = wx.adv.NotificationMessage(
            "Untitled 3000 — review requested",
            "\n".join(f"{w.repo}{w.ref} {w.title}" for w in fresh[:5]),
            parent=frame,
        )
        msg.Show(wx.adv.NotificationMessage.Timeout_Auto)
    except Exception:
        log.exception("desktop notification failed (%s)", text)


class InboxView:
    """One window's part: the status-bar counter, the repository's waiting ones, the quick
    panel."""

    def __init__(self, frame: MainFrame, bridge: ForgeBridge) -> None:
        self.frame = frame
        self.bridge = bridge
        self.controller = bridge.hub.inbox
        self._text = ""
        from untitled3000.ui.extensions import StatusField

        # global across repositories; takes no room while nothing waits (click → menu)
        frame.ext.add_status_field(
            StatusField(STATUS_FIELD, 110, order=50, collapse_when_empty=True, menu=self.menu)
        )
        self.controller.listeners.append(self._changed)

    def close(self) -> None:
        if self._changed in self.controller.listeners:
            self.controller.listeners.remove(self._changed)

    # -- data -------------------------------------------------------------------------------
    @property
    def snapshot(self) -> InboxSnapshot | None:
        return self.controller.snapshot

    def items(self) -> list[WaitingReview]:
        snap = self.snapshot
        return list(snap.items) if snap is not None else []

    def waiting_here(self) -> list[WaitingReview]:
        """The waiting ones of the window's repository (empty when it is not open)."""
        snap = self.snapshot
        fs = self.bridge.fs
        if snap is None or fs is None or not fs.ok or fs.repo is None:
            return []
        ref = fs.repo.ref
        return snap.for_repo(ref.provider, ref.host, ref.path)

    def status_text(self) -> str:
        n = len(self.items())
        if not n or not self.controller.active():
            return ""
        return f"{n} to review"

    # -- updates ----------------------------------------------------------------------------
    def _changed(self) -> None:
        if not self.frame or self.bridge.closed:
            return
        self.update_status()
        self.bridge.pane.inbox_changed()

    def update_status(self) -> None:
        text = self.status_text()
        if text != self._text:
            self._text = text
            self.frame.ext.status.set(STATUS_FIELD, text)

    def menu(self) -> list[tuple[str, str]]:
        here = len(self.waiting_here())
        out: list[tuple[str, str]] = []
        if here:
            out.append((f"Show the {here} Waiting Here", "forge.show_waiting_reviews"))
        out.append(("All Waiting for My Review…", "forge.pick_waiting_review"))
        out.append(("Refresh Review Requests", "forge.refresh_review_requests"))
        return out

    # -- actions ----------------------------------------------------------------------------
    def pick(self) -> None:
        """Quick panel over every waiting one: the window's repository → the pane, another
        repository → the browser."""
        from untitled3000.services.forge.reviews import describe
        from untitled3000.ui.palette import QuickItem

        snap = self.snapshot
        if snap is None:
            if self.controller.active():
                self.controller.start()
                self.controller.poll()
                self.frame.set_status_message("Looking for review requests…")
            else:
                self.frame.set_status_message(
                    "Review requests are not polled (forge.review_poll_seconds = 0)"
                )
            return
        if not snap.items:
            self.frame.set_status_message(f"Nothing waiting for your review — {describe(snap)}")
            return
        here = {w.key for w in self.waiting_here()}
        items = [
            QuickItem(
                f"{w.repo}{w.ref} {w.title}",
                " · ".join(
                    p
                    for p in (
                        w.author,
                        w.reason,
                        "draft" if w.draft else "",
                        model.relative_time(w.updated),
                        "this repository" if w.key in here else w.host,
                    )
                    if p
                ),
                w,
            )
            for w in snap.items
        ]
        self.frame.quick_panel().show(
            items, lambda it: self.open(it.payload), placeholder="Waiting for your review…"
        )

    def open(self, w: WaitingReview) -> None:
        if any(x.key == w.key for x in self.waiting_here()):
            self.bridge.show_in_pane(w.number)
        else:
            dialogs.open_url(w.url)

    def show_here(self) -> None:
        """The pane with the "Waiting for my review" filter."""
        self.bridge.show_waiting()

    def refresh(self) -> None:
        if not self.controller.active():
            self.frame.set_status_message(
                "Review requests are not polled (forge.review_poll_seconds = 0 or forge.enabled)"
            )
            return
        self.controller.start()
        self.controller.poll(force=True)
        self.frame.set_status_message("Looking for review requests…")

    def report(self) -> str:
        from untitled3000.services.forge.reviews import describe

        snap = self.snapshot
        return describe(snap) if snap is not None else ""
