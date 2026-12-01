"""The running editor's side of the single instance: requests from later starts
(``u3k .``, a double-clicked file) open their folder / files in this window.

:meth:`InstanceRequests.handle` runs on the endpoint's listener thread
(``platform.InstanceServer.serve``). It decodes the request, checks the paths there (a
``stat`` may hang on a share — never on the GUI thread), posts the work to the GUI thread
through the :class:`~untitled3000.core.async_bridge.Dispatcher` and answers ``ok`` once the
GUI thread has *taken* the request. If the GUI thread does not take it within
``GUI_TIMEOUT_S`` (a modal loop that stopped dispatching, a hang) the request is withdrawn
and the answer is ``busy``: the sender then starts its own window (without the session)
and nothing is opened twice.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from untitled3000.core.instance import (
    BUSY,
    CLOSING,
    GUI_TIMEOUT_S,
    ProtocolError,
    Reply,
    Request,
    decode_request,
    encode_reply,
)

if TYPE_CHECKING:
    from untitled3000.core.async_bridge import Dispatcher
    from untitled3000.ui.main_frame import MainFrame

log = logging.getLogger(__name__)


class _Job:
    __slots__ = ("files", "folders", "lock", "state", "taken")

    def __init__(self, folders: list[Path], files: list[Path]) -> None:
        self.folders = folders
        self.files = files
        self.lock = threading.Lock()
        # → "taken" / "closing" (GUI thread: done / no window to open it in) or
        # "withdrawn" (timed out)
        self.state = "pending"
        self.taken = threading.Event()


def split_paths(req: Request) -> tuple[list[Path], list[Path]]:
    """``(folders, files)`` of a request (off the GUI thread: it stats each path)."""
    folders: list[Path] = []
    files: list[Path] = []
    for a in req.args:
        p = Path(a)
        try:
            is_dir = p.is_dir()
        except OSError:
            is_dir = False
        (folders if is_dir else files).append(p)
    return folders, files


class InstanceRequests:
    def __init__(
        self,
        dispatcher: Dispatcher,
        window: Callable[[], MainFrame | None],  # None: the window is closing
        *,
        timeout: float = GUI_TIMEOUT_S,
    ) -> None:
        self._dispatcher = dispatcher
        self._window = window
        self._timeout = timeout

    def handle(self, data: bytes) -> bytes:
        """Listener thread: one request → its reply."""
        try:
            req = decode_request(data)
        except ProtocolError as e:
            log.warning("ignoring a request from another start: %s", e)
            return encode_reply(Reply(False, str(e)))
        job = _Job(*split_paths(req))
        log.info("another start hands over %d path(s) from %s", len(req.args), req.cwd)
        self._dispatcher.post(lambda: self._run(job))
        job.taken.wait(self._timeout)
        with job.lock:
            if job.state == "pending":
                job.state = "withdrawn"
                log.warning("the window did not take a request in %.0f s: refused", self._timeout)
                return encode_reply(Reply(False, BUSY))
            if job.state == CLOSING:
                return encode_reply(Reply(False, CLOSING))
        return encode_reply(Reply(True))

    def _run(self, job: _Job) -> None:
        """GUI thread."""
        frame = self._window()
        with job.lock:
            if job.state != "pending":
                return  # the sender gave up and opened its own window
            job.state = "taken" if frame else CLOSING
        job.taken.set()
        if not frame:
            return
        try:
            open_in(frame, job.folders, job.files)
        finally:
            bring_forward(frame)


def open_in(frame: MainFrame, folders: list[Path], files: list[Path]) -> None:
    """What a start with these paths does, in the running window: the first folder becomes
    the project (the current one is parked, as with Open Folder), files open in tabs."""
    if folders:
        if len(folders) > 1:
            log.info("only the first folder is opened: %s", folders[0])
        frame.open_folder(folders[0])
    if files:
        frame.open_files(files, create_missing=True)


def bring_forward(frame: MainFrame) -> None:
    """Restore and raise the window and give it the keyboard focus. Windows: the sender
    allowed us to take the foreground (``platform.send_to_instance``); where the system
    refuses, the taskbar button flashes instead."""
    from untitled3000 import platform

    if frame.IsIconized():
        frame.Iconize(False)
    if not frame.IsShown():
        frame.Show()
    if platform.bring_to_front(frame.GetHandle()):
        return
    frame.Raise()
    if not frame.IsActive():
        frame.RequestUserAttention()
