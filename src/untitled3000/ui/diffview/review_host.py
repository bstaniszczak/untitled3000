"""The window side of a pull / merge request diff tab: :class:`TabReviewHost` implements
:class:`~.review.ReviewHost` with the frame, the forge hub (operations, reloads), the
review pane and the editor (suggestions applied to a buffer as one undo step). The review
logic itself is wx-free (``review.py``)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import TYPE_CHECKING, Any

from untitled3000.core.paths import normalize_path

if TYPE_CHECKING:
    from untitled3000.services.forge import ChangedFile, ChangeRequest, LineEdit, ReviewThread
    from untitled3000.ui.diffview.review import ReviewController
    from untitled3000.ui.diffview.tab import DiffTab
    from untitled3000.ui.editor.view import EditorView
    from untitled3000.ui.forge.hub import ForgeState

log = logging.getLogger(__name__)

VIEWED_STORE = "u3k-forge"  # per-project store of GitLab "viewed" marks (no plugin has "-")


def viewed_store(app: Any, root: Path) -> Any:
    """The project's store of local "viewed" marks (the plugins' per-project storage files:
    a trusted project's ``.untitled/local/``, else the data folder; None when there is
    none)."""
    try:
        return app.plugins.storages.project_store(VIEWED_STORE, root)
    except Exception as e:  # a stand-in app (tests) / no data folder
        log.info("diff view: no store for viewed marks: %s", e)
        return None


class TabReviewHost:
    def __init__(self, tab: DiffTab, fs: ForgeState) -> None:
        self.tab = tab
        self.fs = fs
        self.frame = tab.frame
        self.app = tab.app

    def forge_run(
        self,
        coro: Coroutine[Any, Any, Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[BaseException], None],
    ) -> None:
        tab = self.tab

        def done(result: Any) -> None:
            if tab:
                on_done(result)

        def failed(exc: BaseException) -> None:
            if tab:
                on_error(exc)

        self.app.forge.run(self.fs, coro, on_done=done, on_error=failed, reload=False)

    def forge_changed(self, cr: ChangeRequest) -> None:
        fs = self.fs
        cur = fs.current
        if cur is not None and cur.number == cr.number and not fs.loading:
            self.app.forge.load(fs)  # the editor's threads of the checked-out one

    def open_thread(self, cr: ChangeRequest, thread: ReviewThread) -> None:
        bridge = self.frame.forge
        bridge.show_pane(select=cr)
        from untitled3000.ui.forge.model import thread_label

        self.frame.set_status_message(f"In the pane under Review threads: {thread_label(thread)}")

    def open_link(self, url: str) -> None:
        from untitled3000.ui.external import open_external

        if not open_external(url):
            self.frame.set_status_message("Not opened: only web and e-mail links open from here")

    def _view(self, path: Path) -> EditorView | None:
        return self.frame.find_view(normalize_path(path))

    def buffer_text(self, path: Path) -> str | None:
        view = self._view(path)
        return view.GetText() if view is not None else None

    def apply_local(
        self, path: Path, edit: LineEdit, expect: str | None, done: Callable[[str | None], None]
    ) -> None:
        from untitled3000.ui.diffview.review import inside

        bridge = self.frame.forge
        repo: Any = getattr(self.tab.controller.source, "repo", None)  # ChangeRequestFile
        if repo is None or not inside(repo.git.root, path):  # a path from the forge
            done(f"{path} is outside the repository")
            return

        def arrived(view: EditorView) -> None:
            if not view:
                done("The editor tab closed")
                return
            if expect is not None and view.GetText() != expect:
                done("The file changed meanwhile — try again")
                return
            bridge.apply_edit(view, edit)
            bridge.remap(view)
            done(None)

        if not path.exists() and self._view(path) is None:
            done(f"{path.name} does not exist in the working tree")
            return
        self.frame.open_file(path, then=arrived)

    def show_text(self, cr: ChangeRequest, file: ChangedFile, threads: list[ReviewThread]) -> None:
        self.frame.forge.show_patch(cr, file, threads=threads)


def attach_review(tab: DiffTab) -> ReviewController | None:
    """The review side of ``tab`` when it shows a change request's file."""
    from untitled3000.ui.diffview.review import ChangeRequestFile, attach

    src = tab.controller.source
    if not isinstance(src, ChangeRequestFile) or tab.state is None:
        return None
    fs = tab.app.forge.state_for(tab.state)
    if src.repo.viewed_local and src.repo.viewed_store is None:
        src.repo.viewed_store = viewed_store(tab.app, src.repo.git.root)
    return attach(tab.controller, TabReviewHost(tab, fs))
