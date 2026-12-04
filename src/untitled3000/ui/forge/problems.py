"""Code Review's failed operations in the Problems pane (``hub.problems``).

The rules live in :mod:`untitled3000.core.review_problems` (what an error becomes, when entries
leave, the cap); this class keeps the log in step with an app-wide
:class:`~untitled3000.core.diagnostics.DiagnosticStore` that every window's Problems pane lists
(``ProblemsPane.add_store``). Entries are pseudo URIs (``forge-review:<id>``): the pane shows
the change request in its "File" column and activating a row opens the Code Review pane
(``ForgeBridge.show_problem``). No wx; GUI thread only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from untitled3000.core import review_problems as rp
from untitled3000.core.diagnostics import DiagnosticStore

if TYPE_CHECKING:
    from untitled3000.services.forge import ChangeRequest
    from untitled3000.ui.forge.model import Problem


class ReviewProblems:
    def __init__(self, max_entries: int = rp.MAX_ENTRIES) -> None:
        self.log = rp.ReviewProblemLog(max_entries)
        self.store = DiagnosticStore()  # every entry
        self._shown: dict[int, str] = {}  # entry id -> its text in the store
        self.viewers = rp.RepoViewers()
        self._window_stores: dict[int, DiagnosticStore] = {}  # what each window lists
        self._window_shown: dict[int, dict[int, str]] = {}

    # -- windows ----------------------------------------------------------------------------
    def window_store(self, viewer: int) -> DiagnosticStore:
        """The store a window's Problems pane lists: only entries of the repository the
        window shows (see :meth:`follow`)."""
        store = self._window_stores.get(viewer)
        if store is None:
            store = self._window_stores[viewer] = DiagnosticStore()
            self._window_shown[viewer] = {}
            self._sync()
        return store

    def follow(self, viewer: int, key: str | None) -> None:
        """The window now shows repository ``key``; a repository nobody shows any more
        loses its entries."""
        for gone in self.viewers.set(viewer, key):
            self.log.clear_repo(gone)
        self._sync()

    def release(self, viewer: int) -> None:
        """The window closed."""
        for gone in self.viewers.drop(viewer):
            self.log.clear_repo(gone)
        self._window_stores.pop(viewer, None)
        self._window_shown.pop(viewer, None)
        self._sync()

    # -- from the hub -----------------------------------------------------------------------
    def operation_failed(
        self, repo: str, what: str, problem: Problem, cr: ChangeRequest | None = None
    ) -> rp.ReviewProblem:
        entry = self.log.add_operation(
            repo,
            what,
            problem.message,
            problem.hint,
            number=cr.number if cr is not None else None,
            ref=cr.ref if cr is not None else "",
            title=cr.title if cr is not None else "",
        )
        self._sync()
        return entry

    def operation_ok(self, repo: str, what: str, cr: ChangeRequest | None = None) -> None:
        if self.log.clear_operation(repo, what, cr.number if cr is not None else None):
            self._sync()

    def load_failed(self, repo: str, message: str, hint: str = "") -> None:
        self.log.set_load_failure(repo, message, hint)
        self._sync()

    def load_ok(self, repo: str, *, user_refresh: bool = False) -> None:
        """A load succeeded: "cannot load" goes; after a user refresh the operations' too."""
        changed = self.log.clear_load(repo)
        if user_refresh:
            changed = self.log.clear_operations(repo) or changed
        if changed:
            self._sync()

    @staticmethod
    def status_text(text: str) -> str:
        return rp.short_pointer(text)

    # -- lookups ----------------------------------------------------------------------------
    def entry_for_uri(self, uri: str) -> rp.ReviewProblem | None:
        i = rp.id_of(uri)
        return self.log.get(i) if i is not None else None

    # -- store ------------------------------------------------------------------------------
    def _sync(self) -> None:
        entries = self.log.entries()
        alive = {e.id for e in entries}
        for i in [i for i in self._shown if i not in alive]:
            self.store.clear_uri(rp.uri_of_id(i))
            del self._shown[i]
        for e in entries:
            if self._shown.get(e.id) == rp.text_for(e):
                continue
            self.store.set(rp.uri_for(e), rp.SOURCE, [rp.diagnostic_for(e)])
            self._shown[e.id] = rp.text_for(e)
        for viewer, store in self._window_stores.items():
            shown = self._window_shown[viewer]
            mine = {e.id: e for e in entries if self.viewers.shows(viewer, e.repo)}
            for i in [i for i in shown if i not in mine]:
                store.clear_uri(rp.uri_of_id(i))
                del shown[i]
            for e in mine.values():
                if shown.get(e.id) != rp.text_for(e):
                    store.set(rp.uri_for(e), rp.SOURCE, [rp.diagnostic_for(e)])
                    shown[e.id] = rp.text_for(e)
